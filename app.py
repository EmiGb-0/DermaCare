from datetime import date, datetime, time, timedelta, timezone
import os
from pathlib import Path
import re
from secrets import compare_digest, token_urlsafe
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import click
from flask import Flask, abort, flash, g, redirect, render_template, request, send_from_directory, session, url_for
from flask_mysqldb import MySQL
from MySQLdb import IntegrityError, OperationalError
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.getenv("DERMACARE_SECRET_KEY"),
    MYSQL_HOST=os.getenv("MYSQL_HOST", "localhost"),
    MYSQL_PORT=int(os.getenv("MYSQL_PORT", "3306")),
    MYSQL_USER=os.getenv("MYSQL_USER", "root"),
    MYSQL_PASSWORD=os.getenv("MYSQL_PASSWORD", ""),
    MYSQL_DB=os.getenv("MYSQL_DB", "dermacare"),
    MYSQL_CURSORCLASS="DictCursor",
    MYSQL_CUSTOM_OPTIONS={"init_command": "SET time_zone = '+00:00'"},
    MYSQL_AUTOCOMMIT=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("DERMACARE_SECURE_COOKIE") == "1",
    TEMPLATES_AUTO_RELOAD=True,
)

app.config["DERMACARE_SECRET_KEY"] = app.config["SECRET_KEY"]

mysql = MySQL(app)
ESTADOS = {"pendiente": "Pendiente", "confirmada": "Confirmada", "cancelada": "Cancelada",
           "completada": "Completada", "no_asistio": "No asistió", "en_curso": "En curso",
           "finalizado": "Finalizado", "suspendido": "Suspendido"}


def consultar(sql, datos=(), uno=False):
    with mysql.connection.cursor() as cursor:
        cursor.execute(sql, datos)
        return cursor.fetchone() if uno else cursor.fetchall()


def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = token_urlsafe(32)
    return session["_csrf"]


app.jinja_env.globals.update(csrf_token=csrf_token, estados=ESTADOS)


@app.before_request
def cargar_sesion():
    endpoint = request.endpoint or ""
    privada = endpoint.startswith("paciente_") and endpoint != "paciente_icono"
    administrativa = endpoint.startswith("administrador_")
    clinica = endpoint.startswith("dermatologo_")
    if not (privada or administrativa or clinica or endpoint in {"login", "register", "logout"}):
        return
    if not app.secret_key:
        abort(503, description="Configura DERMACARE_SECRET_KEY.")
    if request.method == "POST":
        token = session.get("_csrf")
        if not token or not compare_digest(token.encode(), request.form.get("_csrf", "").encode()):
            abort(400, description="El formulario caducó. Recarga la página.")
    g.paciente = None
    g.usuario = None
    if session.get("id"):
        g.usuario = consultar("""
            SELECT u.id AS usuario_id, u.nombre, u.apellidos, u.rol, u.correo, u.hash_contrasena,
                   p.id, p.telefono, p.fecha_nacimiento, d.id AS dermatologo_id
            FROM usuario u
            LEFT JOIN paciente p ON p.usuario_id = u.id
            LEFT JOIN dermatologo d ON d.usuario_id = u.id
            WHERE u.id = %s AND u.estado = 'activo'
        """, (session["id"],), uno=True)
        if g.usuario and g.usuario["rol"] == "paciente" and g.usuario["id"]:
            g.paciente = g.usuario
    if administrativa:
        if not g.usuario:
            return redirect(url_for("login"))
        if g.usuario["rol"] != "administrador":
            abort(403)
    if clinica:
        if not g.usuario:
            return redirect(url_for("login"))
        if g.usuario["rol"] != "dermatologo" or not g.usuario["dermatologo_id"]:
            abort(403)
    if privada and g.paciente is None:
        return redirect(url_for("login"))


@app.after_request
def evitar_cache_privada(response):
    endpoint = request.endpoint or ""
    if (endpoint in {"login", "register", "logout"} or endpoint.startswith(("administrador_", "dermatologo_"))
            or (endpoint.startswith("paciente_") and endpoint != "paciente_icono")):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.errorhandler(OperationalError)
def error_mysql(error):
    app.logger.error("Error MySQL %s", error.args[0])
    return "No se pudo completar la operación con MySQL.", 503


@app.route("/", methods=["GET", "POST"])
@app.route("/login", methods=["GET", "POST"])
def login():
    if g.usuario and g.usuario["rol"] == "administrador":
        return redirect(url_for("administrador_dashboard"))
    if g.usuario and g.usuario["rol"] == "dermatologo" and g.usuario["dermatologo_id"]:
        return redirect(url_for("dermatologo_dashboard"))
    if g.paciente:
        return redirect(url_for("paciente_inicio"))
    if request.method == "POST":
        correo = request.form.get("correo", "").strip()
        contrasena = request.form.get("contrasena", "")
        usuario = None
        if 1 <= len(correo) <= 254 and 1 <= len(contrasena) <= 128:
            usuario = consultar("""
                SELECT u.id, u.hash_contrasena, u.rol FROM usuario u
                LEFT JOIN paciente p ON p.usuario_id = u.id
                LEFT JOIN dermatologo d ON d.usuario_id = u.id
                WHERE u.correo = %s AND u.estado = 'activo'
                  AND (u.rol = 'administrador' OR (u.rol = 'paciente' AND p.id IS NOT NULL)
                       OR (u.rol = 'dermatologo' AND d.id IS NOT NULL))
            """, (correo,), uno=True)
        if usuario and check_password_hash(usuario["hash_contrasena"], contrasena):
            session.clear()
            session["id"] = usuario["id"]
            destino = {
                "administrador": "administrador_dashboard",
                "dermatologo": "dermatologo_dashboard",
                "paciente": "paciente_inicio",
            }[usuario["rol"]]
            return redirect(url_for(destino), 303)
        flash("Correo o contraseña incorrectos.", "error")
    return render_template("login.html")


def telefono_valido(valor):
    return (bool(re.fullmatch(r"\+?[0-9 ()-]{10,25}", valor))
            and 10 <= len(re.sub(r"[^0-9]", "", valor)) <= 15)


def datos_personales():
    campos = ("nombre", "apellidos", "correo", "telefono", "fecha_nacimiento")
    datos = {campo: request.form.get(campo, "").strip() for campo in campos}
    try:
        nacimiento = date.fromisoformat(datos["fecha_nacimiento"])
    except ValueError:
        nacimiento = None
    if not (1 <= len(datos["nombre"]) <= 100 and 1 <= len(datos["apellidos"]) <= 150
            and len(datos["correo"]) <= 254 and re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", datos["correo"])
            and telefono_valido(datos["telefono"])
            and nacimiento and date(1900, 1, 1) <= nacimiento <= date.today()):
        raise ValueError("Revisa el nombre, apellidos, correo, teléfono y fecha de nacimiento.")
    return datos, nacimiento


def contrasena_nueva():
    valor = request.form.get("contrasena", "")
    if not 8 <= len(valor) <= 128 or not valor.strip() or valor != request.form.get("confirmacion"):
        raise ValueError("Usa al menos ocho caracteres y confirma la misma contraseña.")
    return generate_password_hash(valor)


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        try:
            datos, nacimiento = datos_personales()
            tipo = request.form.get("tipo_documento", "")
            documento = request.form.get("numero_documento", "").strip().upper()
            if tipo not in {"CURP", "INE", "PASAPORTE", "OTRO"} or not re.fullmatch(r"[A-Z0-9-]{3,64}", documento):
                raise ValueError("Revisa el tipo y número de documento.")
            clave = contrasena_nueva()
            conexion = mysql.connection
            conexion.begin()
            try:
                with conexion.cursor() as cursor:
                    cursor.execute("""
                        INSERT INTO usuario (nombre, apellidos, correo, hash_contrasena, rol)
                        VALUES (%s, %s, %s, %s, 'paciente')
                    """, (datos["nombre"], datos["apellidos"], datos["correo"], clave))
                    cursor.execute("""
                        INSERT INTO paciente (usuario_id, tipo_documento, numero_documento, fecha_nacimiento, telefono)
                        VALUES (%s, %s, %s, %s, %s)
                    """, (cursor.lastrowid, tipo, documento, nacimiento, datos["telefono"]))
                conexion.commit()
            except Exception:
                conexion.rollback()
                raise
        except ValueError as error:
            flash(str(error), "error")
        except IntegrityError as error:
            if error.args[0] != 1062:
                raise
            flash("El correo o documento ya está registrado.", "error")
        else:
            flash("Cuenta creada. Ya puedes iniciar sesión.", "success")
            return redirect(url_for("login"), 303)
    return render_template("register.html", datos=request.form, hoy=date.today())


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"), 303)


@app.get("/img/paciente/<nombre>.svg")
def paciente_icono(nombre):
    return send_from_directory(Path(app.root_path) / "img" / "paciente", f"{nombre}.svg")


def servicios():
    return consultar("SELECT * FROM servicio WHERE estado = 'activo' ORDER BY nombre")


def citas(historial=False):
    filas = consultar("""
        SELECT c.*, s.nombre AS servicio, cl.nombre AS clinica, cl.zona_horaria,
               CONCAT_WS(' ', u.nombre, u.apellidos) AS profesional
        FROM cita c JOIN servicio s ON s.id = c.servicio_id JOIN clinica cl ON cl.id = c.clinica_id
        LEFT JOIN dermatologo d ON d.id = c.dermatologo_id LEFT JOIN usuario u ON u.id = d.usuario_id
        WHERE c.paciente_id = %s AND
              (c.inicio <= UTC_TIMESTAMP() OR c.estado NOT IN ('pendiente', 'confirmada')) = %s
        ORDER BY c.inicio, c.id
    """, (g.paciente["id"], historial))
    for cita in filas:
        cita["local"] = cita["inicio"].replace(tzinfo=timezone.utc).astimezone(ZoneInfo(cita["zona_horaria"]))
    return filas


def tratamientos():
    return consultar("""
        SELECT t.*, s.nombre AS servicio, CONCAT_WS(' ', u.nombre, u.apellidos) AS profesional
        FROM tratamiento t JOIN diagnostico d ON d.id = t.diagnostico_id
        JOIN consulta co ON co.id = d.consulta_id JOIN cita c ON c.id = co.cita_id
        JOIN servicio s ON s.id = c.servicio_id
        LEFT JOIN dermatologo de ON de.id = c.dermatologo_id LEFT JOIN usuario u ON u.id = de.usuario_id
        WHERE c.paciente_id = %s AND c.estado = 'completada' ORDER BY t.fecha_inicio DESC
    """, (g.paciente["id"],))


@app.get("/paciente")
def paciente_inicio():
    proximas = citas()
    indicaciones = tratamientos()
    return render_template("paciente/inicio.html", cita=proximas[0] if proximas else None,
                           tratamiento=next((t for t in indicaciones if t["estado"] == "en_curso"), None))


@app.get("/paciente/servicios")
def paciente_servicios():
    return render_template("paciente/servicios.html", servicios=servicios())


@app.get("/paciente/citas")
def paciente_citas():
    return render_template("paciente/citas.html", citas=citas())


@app.get("/paciente/citas/historial")
def paciente_historial_citas():
    anteriores = citas(True)
    mes = request.args.get("mes", "")
    meses = sorted({c["local"].strftime("%Y-%m") for c in anteriores}, reverse=True)
    return render_template("paciente/historial_citas.html", meses=meses, mes=mes,
                           citas=[c for c in reversed(anteriores) if not mes or c["local"].strftime("%Y-%m") == mes])


@app.get("/paciente/tratamientos")
def paciente_tratamientos():
    return render_template("paciente/tratamientos.html", tratamientos=tratamientos())


@app.post("/paciente/citas/<int:cita_id>/cancelar")
def paciente_cancelar_cita(cita_id):
    with mysql.connection.cursor() as cursor:
        cursor.execute("""
            UPDATE cita SET estado = 'cancelada', motivo_cancelacion = 'Cancelada por el paciente'
            WHERE id = %s AND paciente_id = %s AND inicio > UTC_TIMESTAMP()
              AND estado IN ('pendiente', 'confirmada')
        """, (cita_id, g.paciente["id"]))
        cancelada = cursor.rowcount == 1
    flash("Cita cancelada." if cancelada else "Esta cita ya no se puede cancelar.",
          "success" if cancelada else "error")
    return redirect(url_for("paciente_citas"), 303)


@app.route("/paciente/perfil", methods=["GET", "POST"])
def paciente_perfil():
    datos = g.paciente
    if request.method == "POST":
        datos = request.form
        try:
            datos, nacimiento = datos_personales()
            clave = None
            if any(request.form.get(campo) for campo in ("actual", "contrasena", "confirmacion")):
                actual = request.form.get("actual", "")
                if not 1 <= len(actual) <= 128 or not check_password_hash(g.paciente["hash_contrasena"], actual):
                    raise ValueError("La contraseña actual no es correcta.")
                clave = contrasena_nueva()
            with mysql.connection.cursor() as cursor:
                cursor.execute("""
                    UPDATE usuario u JOIN paciente p ON p.usuario_id = u.id
                    SET u.nombre = %s, u.apellidos = %s, u.correo = %s, p.telefono = %s,
                        p.fecha_nacimiento = %s, u.hash_contrasena = COALESCE(%s, u.hash_contrasena)
                    WHERE p.id = %s AND u.hash_contrasena = %s
                """, (datos["nombre"], datos["apellidos"], datos["correo"], datos["telefono"], nacimiento,
                      clave, g.paciente["id"], g.paciente["hash_contrasena"]))
                if clave and not cursor.rowcount:
                    raise ValueError("La contraseña cambió. Vuelve a cargar el formulario.")
        except ValueError as error:
            flash(str(error), "error")
        except IntegrityError as error:
            if error.args[0] != 1062:
                raise
            flash("Ese correo ya está en uso.", "error")
        else:
            flash("Cambios guardados.", "success")
            return redirect(url_for("paciente_perfil"), 303)
    return render_template("paciente/perfil.html", datos=datos, hoy=date.today())


def disponibilidad(servicio, profesional_id, clinica, dia, cita_id, *, paciente_id=None):
    zona = ZoneInfo(clinica["zona_horaria"])
    hoy = datetime.now(zona).date()
    if not hoy <= dia <= hoy + timedelta(days=90):
        return {}
    ventanas = consultar("""
        SELECT GREATEST(h.hora_apertura, d.hora_inicio) AS inicio,
               LEAST(h.hora_cierre, d.hora_fin) AS fin
        FROM horario_clinica h JOIN disponibilidad_dermatologo d ON d.dia_semana = h.dia_semana
        WHERE h.clinica_id = %s AND d.dermatologo_id = %s AND h.dia_semana = %s
    """, (clinica["id"], profesional_id, dia.isoweekday()))
    medianoche = datetime.combine(dia, time.min, tzinfo=zona)
    def utc(valor):
        return valor.astimezone(timezone.utc).replace(tzinfo=None)

    ocupadas = consultar("""
        SELECT inicio, fin FROM cita WHERE (dermatologo_id = %s OR paciente_id = %s)
        AND estado IN ('pendiente', 'confirmada') AND id <> %s AND inicio < %s AND fin > %s
    """, (profesional_id, paciente_id if paciente_id is not None else g.paciente["id"], cita_id or 0,
          utc(medianoche + timedelta(days=1)), utc(medianoche)))
    ahora = datetime.now(timezone.utc).replace(tzinfo=None)
    duracion = timedelta(minutes=servicio["duracion_minutos"])
    horarios = {}
    for ventana in ventanas:
        local = medianoche + ventana["inicio"]
        cierre = medianoche + ventana["fin"]
        while local + duracion <= cierre:
            inicio, fin = utc(local), utc(local) + duracion
            if (inicio > ahora and fin <= utc(cierre)
                    and inicio.replace(tzinfo=timezone.utc).astimezone(zona) == local
                    and not any(c["inicio"] < fin and c["fin"] > inicio for c in ocupadas)):
                horarios[local.strftime("%H:%M")] = (inicio, fin)
            local += timedelta(minutes=15)
    return dict(sorted(horarios.items()))


@app.route("/paciente/citas/nueva", methods=["GET", "POST"])
def paciente_solicitar_cita():
    datos = request.form if request.method == "POST" else request.args
    cita_id = datos.get("cita", type=int)
    cita = None
    if datos.get("cita"):
        cita = next((c for c in citas() if c["id"] == cita_id), None)
        if not cita:
            abort(404)
    servicio_id = datos.get("servicio", cita["servicio_id"] if cita else None, type=int)
    profesional_id = datos.get("profesional", cita["dermatologo_id"] if cita else None, type=int)
    clinica_id = datos.get("clinica", cita["clinica_id"] if cita else None, type=int)
    fecha = datos.get("fecha", "")
    catalogo = servicios()
    clinicas = consultar("SELECT id, nombre, zona_horaria FROM clinica ORDER BY nombre")
    profesionales = consultar("""
        SELECT d.id, CONCAT_WS(' ', u.nombre, u.apellidos) AS nombre
        FROM dermatologo d JOIN usuario u ON u.id = d.usuario_id
        JOIN dermatologo_servicio ds ON ds.dermatologo_id = d.id
        WHERE u.estado = 'activo' AND ds.servicio_id = %s ORDER BY nombre
    """, (servicio_id,)) if servicio_id else []
    servicio = next((s for s in catalogo if s["id"] == servicio_id), None)
    clinica = next((c for c in clinicas if c["id"] == clinica_id), None)
    profesional = next((p for p in profesionales if p["id"] == profesional_id), None)
    try:
        dia = date.fromisoformat(fecha)
    except ValueError:
        dia = None
    completa = bool(servicio and profesional and clinica and dia)
    motivo = request.form.get("motivo", cita["motivo"] or "" if cita else "").strip()
    if request.method == "POST":
        conexion = mysql.connection
        conexion.begin()
        try:
            if not completa or len(motivo) > 500:
                raise ValueError("Revisa el servicio, profesional, clínica, fecha y motivo.")
            consultar("SELECT id FROM paciente WHERE id = %s FOR UPDATE", (g.paciente["id"],), uno=True)
            consultar("SELECT id FROM dermatologo WHERE id = %s FOR UPDATE", (profesional_id,), uno=True)
            horario = disponibilidad(servicio, profesional_id, clinica, dia, cita_id).get(datos.get("horario"))
            if not horario:
                raise ValueError("Ese horario ya no está disponible. Elige otro.")
            with conexion.cursor() as cursor:
                valores = (servicio_id, profesional_id, clinica_id, *horario, motivo or None, g.paciente["id"])
                if cita:
                    cursor.execute("""
                        UPDATE cita SET servicio_id=%s, dermatologo_id=%s, clinica_id=%s, inicio=%s, fin=%s,
                            motivo=%s, estado='pendiente'
                        WHERE paciente_id=%s AND id=%s AND inicio > UTC_TIMESTAMP()
                            AND estado IN ('pendiente','confirmada')
                    """, (*valores, cita_id))
                    if not cursor.rowcount:
                        raise ValueError("Esta cita ya no se puede reprogramar.")
                else:
                    cursor.execute("""
                        INSERT INTO cita (servicio_id, dermatologo_id, clinica_id, inicio, fin, motivo, paciente_id)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """, valores)
            conexion.commit()
        except ValueError as error:
            conexion.rollback()
            flash(str(error), "error")
        except Exception:
            conexion.rollback()
            raise
        else:
            flash("El horario quedó pendiente de confirmación.", "success")
            return redirect(url_for("paciente_citas"), 303)

    horarios = disponibilidad(servicio, profesional_id, clinica, dia, cita_id) if completa else {}
    hoy = datetime.now(ZoneInfo(clinica["zona_horaria"] if clinica else "America/Mexico_City")).date()
    return render_template("paciente/solicitar_cita.html", servicios=catalogo, clinicas=clinicas,
                           profesionales=profesionales, servicio=servicio, clinica=clinica, profesional=profesional,
                           fecha=fecha, horarios=horarios, completa=completa, cita=cita, motivo=motivo,
                           hoy=hoy, fecha_limite=hoy + timedelta(days=90))


# Dermatólogo
CITAS_DERMATOLOGO = """
    SELECT c.id, c.paciente_id, c.estado, c.motivo, c.inicio, c.fin, cl.zona_horaria,
           cl.nombre AS clinica, s.nombre AS servicio, CONCAT_WS(' ', u.nombre, u.apellidos) AS paciente,
           co.id AS consulta_id
    FROM cita c JOIN paciente p ON p.id=c.paciente_id JOIN usuario u ON u.id=p.usuario_id
    JOIN clinica cl ON cl.id=c.clinica_id JOIN servicio s ON s.id=c.servicio_id
    LEFT JOIN consulta co ON co.cita_id=c.id
    WHERE c.dermatologo_id=%s
"""


def agenda_dermatologo(filtro="", proximas=False):
    doctor_id = g.usuario["dermatologo_id"]
    if proximas:
        citas = consultar(CITAS_DERMATOLOGO + """
            AND c.estado IN ('pendiente','confirmada') AND c.fin > UTC_TIMESTAMP()
            ORDER BY c.inicio LIMIT 8
        """, (doctor_id,))
    else:
        citas = consultar(CITAS_DERMATOLOGO + """
            AND (%s='' OR c.estado=%s) ORDER BY c.inicio DESC, c.id DESC
        """, (doctor_id, filtro, filtro))
    ahora = datetime.now(timezone.utc).replace(tzinfo=None)
    for cita in citas:
        cita["local"] = cita["inicio"].replace(tzinfo=timezone.utc).astimezone(ZoneInfo(cita["zona_horaria"]))
        cita["atendible"] = cita["estado"] == "confirmada" and cita["inicio"] <= ahora and not cita["consulta_id"]
    return citas


@app.get("/dermatologo")
def dermatologo_dashboard():
    return render_template("dermatologo/dashboard.html", citas=agenda_dermatologo(proximas=True))


@app.get("/dermatologo/citas")
def dermatologo_citas():
    filtro = request.args.get("estado", "")
    return render_template("dermatologo/citas.html", citas=agenda_dermatologo(filtro), filtro=filtro)


def pacientes_dermatologo(paciente_id=None):
    return consultar("""
        SELECT p.id, p.fecha_nacimiento, p.telefono, CONCAT_WS(' ', u.nombre, u.apellidos) AS nombre
        FROM paciente p JOIN usuario u ON u.id=p.usuario_id
        WHERE (%s IS NULL OR p.id=%s) AND (
            EXISTS (SELECT 1 FROM asignacion_paciente a WHERE a.paciente_id=p.id AND a.dermatologo_id=%s
                    AND a.fecha_inicio <= %s AND (a.fecha_fin IS NULL OR a.fecha_fin >= %s))
            OR EXISTS (SELECT 1 FROM cita c WHERE c.paciente_id=p.id AND c.dermatologo_id=%s
                       AND c.estado IN ('confirmada','completada'))
        )
        ORDER BY u.apellidos, u.nombre
    """, (paciente_id, paciente_id, g.usuario["dermatologo_id"], date.today(), date.today(), g.usuario["dermatologo_id"]))


@app.get("/dermatologo/pacientes")
def dermatologo_pacientes():
    return render_template("dermatologo/pacientes.html", pacientes=pacientes_dermatologo())


@app.get("/dermatologo/historial")
def dermatologo_historial():
    paciente_id = request.args.get("paciente", type=int)
    if not paciente_id:
        return redirect(url_for("dermatologo_pacientes"))
    pacientes = pacientes_dermatologo(paciente_id)
    if not pacientes:
        abort(404)
    consultas = consultar("""
        SELECT co.id, co.fecha_atencion, co.antecedentes, co.hallazgos, co.notas_clinicas, s.nombre AS servicio
        FROM consulta co JOIN cita c ON c.id=co.cita_id JOIN servicio s ON s.id=c.servicio_id
        WHERE c.dermatologo_id=%s AND c.paciente_id=%s ORDER BY co.fecha_atencion DESC
    """, (g.usuario["dermatologo_id"], paciente_id))
    return render_template("dermatologo/historialclinico.html", paciente=pacientes[0], consultas=consultas)


@app.route("/dermatologo/consulta", methods=["GET", "POST"])
def dermatologo_consulta():
    if request.method == "GET":
        citas = [c for c in agenda_dermatologo("confirmada") if c["atendible"]]
        cita_id = request.args.get("cita", type=int)
        return render_template("dermatologo/consulta.html", citas=citas, cita_id=cita_id)

    cita_id = request.form.get("cita_id", type=int)
    antecedentes, hallazgos, notas = (
        request.form.get(campo, "").strip() for campo in ("antecedentes", "hallazgos", "notas")
    )
    if not cita_id or not hallazgos or any(len(texto) > 4000 for texto in (antecedentes, hallazgos, notas)):
        flash("Selecciona una cita y registra los hallazgos. Cada campo acepta hasta 4000 caracteres.", "error")
        return redirect(url_for("dermatologo_consulta", cita=cita_id), 303)

    conexion = mysql.connection
    conexion.begin()
    try:
        with conexion.cursor() as cursor:
            cursor.execute("""
                UPDATE cita SET estado='completada'
                WHERE id=%s AND dermatologo_id=%s AND estado='confirmada' AND inicio <= UTC_TIMESTAMP()
            """, (cita_id, g.usuario["dermatologo_id"]))
            if cursor.rowcount != 1:
                raise ValueError("La cita ya fue atendida o no está disponible para registrar una consulta.")
            cursor.execute("""
                INSERT INTO consulta (cita_id, fecha_atencion, antecedentes, hallazgos, notas_clinicas)
                VALUES (%s,UTC_TIMESTAMP(),%s,%s,%s)
            """, (cita_id, antecedentes or None, hallazgos, notas or None))
            consulta_id = cursor.lastrowid
        conexion.commit()
    except (ValueError, IntegrityError) as error:
        conexion.rollback()
        flash(str(error) if isinstance(error, ValueError) else "La cita ya tiene una consulta registrada.", "error")
        return redirect(url_for("dermatologo_consulta", cita=cita_id), 303)
    except Exception:
        conexion.rollback()
        raise
    flash("Consulta registrada. Puedes agregar el diagnóstico.", "success")
    return redirect(url_for("dermatologo_diagnosticos", consulta=consulta_id), 303)


@app.route("/dermatologo/diagnosticos", methods=["GET", "POST"])
def dermatologo_diagnosticos():
    doctor_id = g.usuario["dermatologo_id"]
    consulta_id = (request.form if request.method == "POST" else request.args).get("consulta", type=int)
    consultas = consultar("""
        SELECT co.id, co.fecha_atencion, CONCAT_WS(' ',u.nombre,u.apellidos) AS paciente
        FROM consulta co JOIN cita c ON c.id=co.cita_id
        JOIN paciente p ON p.id=c.paciente_id JOIN usuario u ON u.id=p.usuario_id
        WHERE c.dermatologo_id=%s ORDER BY co.fecha_atencion DESC
    """, (doctor_id,))
    consulta = next((co for co in consultas if co["id"] == consulta_id), None)
    if consulta_id and not consulta:
        abort(404)
    diagnosticos = consultar("""
        SELECT id, descripcion, codigo_clinico, es_principal FROM diagnostico
        WHERE consulta_id=%s ORDER BY es_principal DESC, id
    """, (consulta_id,)) if consulta else []
    if request.method == "POST":
        if not consulta:
            abort(400)
        try:
            with mysql.connection.cursor() as cursor:
                accion = request.form.get("accion")
                if accion == "diagnostico":
                    descripcion = request.form.get("descripcion", "").strip()
                    codigo = request.form.get("codigo", "").strip()
                    if not 1 <= len(descripcion) <= 4000 or len(codigo) > 32:
                        raise ValueError("Revisa la descripción y el código clínico.")
                    cursor.execute("""
                        INSERT INTO diagnostico (consulta_id, descripcion, codigo_clinico, es_principal)
                        VALUES (%s,%s,%s,%s)
                    """, (consulta_id, descripcion, codigo or None, request.form.get("principal") == "1"))
                elif accion == "tratamiento":
                    diagnostico_id = request.form.get("diagnostico_id", type=int)
                    if not any(d["id"] == diagnostico_id for d in diagnosticos):
                        abort(404)
                    nombre, indicaciones, frecuencia = (
                        request.form.get(campo, "").strip() for campo in ("nombre", "indicaciones", "frecuencia")
                    )
                    try:
                        inicio = date.fromisoformat(request.form.get("fecha_inicio", ""))
                        fin_raw = request.form.get("fecha_fin", "")
                        fin = date.fromisoformat(fin_raw) if fin_raw else None
                    except ValueError as error:
                        raise ValueError("Ingresa fechas válidas para el tratamiento.") from error
                    if not (1 <= len(nombre) <= 150 and 1 <= len(indicaciones) <= 4000
                            and len(frecuencia) <= 150 and (fin is None or fin >= inicio)):
                        raise ValueError("Revisa el nombre, las indicaciones y las fechas del tratamiento.")
                    cursor.execute("""
                        INSERT INTO tratamiento (diagnostico_id,nombre,indicaciones,frecuencia,fecha_inicio,fecha_fin)
                        VALUES (%s,%s,%s,%s,%s,%s)
                    """, (diagnostico_id, nombre, indicaciones, frecuencia or None, inicio, fin))
                else:
                    abort(400)
        except ValueError as error:
            flash(str(error), "error")
        except IntegrityError as error:
            if error.args[0] != 1062:
                raise
            flash("Esta consulta ya tiene un diagnóstico principal.", "error")
        else:
            flash("Datos guardados.", "success")
        return redirect(url_for("dermatologo_diagnosticos", consulta=consulta_id), 303)
    tratamientos = consultar("""
        SELECT t.id, t.diagnostico_id, t.nombre, t.indicaciones, t.estado
        FROM tratamiento t JOIN diagnostico d ON d.id=t.diagnostico_id
        WHERE d.consulta_id=%s ORDER BY t.id DESC
    """, (consulta_id,)) if consulta else []
    return render_template("dermatologo/diagnosticos.html", consultas=consultas, consulta=consulta,
                           diagnosticos=diagnosticos, tratamientos=tratamientos, hoy=date.today())


@app.route("/dermatologo/seguimiento", methods=["GET", "POST"])
def dermatologo_seguimiento():
    doctor_id = g.usuario["dermatologo_id"]
    tratamiento_id = (request.form if request.method == "POST" else request.args).get("tratamiento", type=int)
    tratamientos = consultar("""
        SELECT t.id, t.nombre, t.estado, t.fecha_inicio, t.fecha_fin,
               CONCAT_WS(' ',u.nombre,u.apellidos) AS paciente
        FROM tratamiento t JOIN diagnostico dg ON dg.id=t.diagnostico_id JOIN consulta co ON co.id=dg.consulta_id
        JOIN cita c ON c.id=co.cita_id JOIN paciente p ON p.id=c.paciente_id JOIN usuario u ON u.id=p.usuario_id
        WHERE c.dermatologo_id=%s ORDER BY t.id DESC
    """, (doctor_id,))
    tratamiento = next((t for t in tratamientos if t["id"] == tratamiento_id), None)
    if tratamiento_id and not tratamiento:
        abort(404)
    hoy = date.today()
    if request.method == "POST":
        if not tratamiento:
            abort(400)
        evolucion, observaciones = (request.form.get(campo, "").strip() for campo in ("evolucion", "observaciones"))
        revision = request.form.get("revision", "")
        estado = request.form.get("estado", "")
        try:
            proxima = date.fromisoformat(revision) if revision else None
            if not (1 <= len(evolucion) <= 4000 and len(observaciones) <= 4000
                    and (proxima is None or proxima >= hoy) and tratamiento["fecha_inicio"] <= hoy
                    and estado in {"en_curso", "finalizado", "suspendido"}):
                raise ValueError
        except ValueError:
            flash("Revisa la evolución, el estado y la fecha de la próxima revisión.", "error")
        else:
            conexion = mysql.connection
            conexion.begin()
            try:
                with conexion.cursor() as cursor:
                    cursor.execute("UPDATE tratamiento SET estado=%s WHERE id=%s", (estado, tratamiento_id))
                    cursor.execute("""
                        INSERT INTO seguimiento (tratamiento_id,dermatologo_id,fecha,evolucion,observaciones,proxima_revision)
                        VALUES (%s,%s,%s,%s,%s,%s)
                    """, (tratamiento_id, doctor_id, hoy, evolucion, observaciones or None, proxima))
                conexion.commit()
            except Exception:
                conexion.rollback()
                raise
            flash("Seguimiento registrado.", "success")
        return redirect(url_for("dermatologo_seguimiento", tratamiento=tratamiento_id), 303)
    seguimientos = consultar("""
        SELECT fecha, evolucion, observaciones, proxima_revision FROM seguimiento
        WHERE tratamiento_id=%s AND dermatologo_id=%s ORDER BY fecha DESC, id DESC
    """, (tratamiento_id, doctor_id)) if tratamiento else []
    return render_template("dermatologo/seguimiento.html", tratamientos=tratamientos, tratamiento=tratamiento,
                           seguimientos=seguimientos, hoy=hoy)




# Administrador
@app.cli.command("crear-admin")
@click.option("--nombre", prompt=True)
@click.option("--apellidos", prompt=True)
@click.option("--correo", prompt=True)
@click.password_option()
def crear_admin(nombre, apellidos, correo, password):
    nombre, apellidos, correo = nombre.strip(), apellidos.strip(), correo.strip().lower()
    if not (1 <= len(nombre) <= 100 and 1 <= len(apellidos) <= 150
            and len(correo) <= 254 and re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", correo)
            and 8 <= len(password) <= 128 and password.strip()):
        raise click.ClickException("Revisa los datos. La contraseña debe tener de 8 a 128 caracteres.")
    try:
        with mysql.connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO usuario (nombre, apellidos, correo, hash_contrasena, rol)
                VALUES (%s, %s, %s, %s, 'administrador')
            """, (nombre, apellidos, correo, generate_password_hash(password)))
    except IntegrityError as error:
        if error.args[0] != 1062:
            raise
        raise click.ClickException("El correo ya está registrado.") from error
    click.echo("Administrador creado.")


@app.get("/administrador")
def administrador_dashboard():
    resumen = consultar("""
        SELECT (SELECT COUNT(*) FROM paciente p JOIN usuario u ON u.id = p.usuario_id WHERE u.estado = 'activo') AS pacientes,
               (SELECT COUNT(*) FROM dermatologo d JOIN usuario u ON u.id = d.usuario_id WHERE u.estado = 'activo') AS dermatologos,
               (SELECT COUNT(*) FROM cita WHERE estado = 'pendiente') AS pendientes,
               (SELECT COUNT(*) FROM servicio WHERE estado = 'activo') AS servicios
    """, uno=True)
    proximas = consultar("""
        SELECT c.id, c.inicio, c.estado, cl.zona_horaria, s.nombre AS servicio,
               CONCAT_WS(' ', u.nombre, u.apellidos) AS paciente
        FROM cita c JOIN paciente p ON p.id = c.paciente_id JOIN usuario u ON u.id = p.usuario_id
        JOIN clinica cl ON cl.id = c.clinica_id JOIN servicio s ON s.id = c.servicio_id
        WHERE c.inicio > UTC_TIMESTAMP() AND c.estado IN ('pendiente', 'confirmada')
        ORDER BY c.inicio LIMIT 8
    """)
    for cita in proximas:
        cita["local"] = cita["inicio"].replace(tzinfo=timezone.utc).astimezone(ZoneInfo(cita["zona_horaria"]))
    return render_template("administrador/dashboard.html", resumen=resumen, proximas=proximas)


def cuenta_admin_formulario():
    nombre, apellidos, correo = (request.form.get(campo, "").strip() for campo in ("nombre", "apellidos", "correo"))
    if not (1 <= len(nombre) <= 100 and 1 <= len(apellidos) <= 150
            and len(correo) <= 254 and re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", correo)):
        raise ValueError("Revisa el nombre, los apellidos y el correo.")
    return nombre, apellidos, correo.lower()


def guardar_cuenta(cursor, nombre, apellidos, correo, clave, rol, usuario_id=None):
    if usuario_id:
        cursor.execute("""
            UPDATE usuario SET nombre=%s, apellidos=%s, correo=%s,
                hash_contrasena=COALESCE(%s, hash_contrasena) WHERE id=%s AND rol=%s
        """, (nombre, apellidos, correo, clave, usuario_id, rol))
        return usuario_id
    cursor.execute("""
        INSERT INTO usuario (nombre, apellidos, correo, hash_contrasena, rol) VALUES (%s,%s,%s,%s,%s)
    """, (nombre, apellidos, correo, clave, rol))
    return cursor.lastrowid


@app.route("/administrador/usuarios", methods=["GET", "POST"])
def administrador_usuarios():
    if request.method == "POST":
        accion = request.form.get("accion", "estado")
        if accion != "guardar":
            return cambiar_cuenta(accion)
        usuario_id = request.form.get("usuario_id", type=int)
    else:
        usuario_id = request.args.get("id", type=int)
    usuario = consultar("""
        SELECT id, nombre, apellidos, correo, rol FROM usuario WHERE id=%s
    """, (usuario_id,), uno=True) if usuario_id else None
    if usuario_id and not usuario:
        abort(404)

    formulario = usuario or {}
    if request.method == "POST":
        formulario = request.form
        try:
            nombre, apellidos, correo = cuenta_admin_formulario()
            cambia_clave = not usuario or request.form.get("contrasena") or request.form.get("confirmacion")
            clave = contrasena_nueva() if cambia_clave else None
            with mysql.connection.cursor() as cursor:
                guardar_cuenta(cursor, nombre, apellidos, correo, clave,
                               usuario["rol"] if usuario else "administrador", usuario_id)
        except ValueError as error:
            flash(str(error), "error")
        except IntegrityError as error:
            if error.args[0] != 1062:
                raise
            flash("Ese correo ya está registrado.", "error")
        else:
            flash("Cuenta guardada.", "success")
            return redirect(url_for("administrador_usuarios"), 303)

    usuarios = consultar("""
        SELECT u.id, u.nombre, u.apellidos, u.correo, u.rol, u.estado,
               p.id AS paciente_id, d.id AS dermatologo_id
        FROM usuario u LEFT JOIN paciente p ON p.usuario_id=u.id
        LEFT JOIN dermatologo d ON d.usuario_id=u.id ORDER BY u.id DESC
    """)
    return render_template("administrador/usuarios.html", usuarios=usuarios, usuario_editado=usuario,
                           formulario=formulario, mostrar_formulario=bool(usuario or request.method == "POST"
                                                                          or request.args.get("nuevo")))


def cambiar_cuenta(accion):
    usuario_id = request.form.get("usuario_id", type=int)
    estado = request.form.get("estado")
    if not usuario_id or accion not in {"estado", "eliminar"} or (accion == "estado" and estado not in {"activo", "inactivo"}):
        abort(400)
    destinos = {"pacientes": "administrador_pacientes", "dermatologos": "administrador_dermatologos"}
    destino = destinos.get(request.form.get("volver"), "administrador_usuarios")
    actor_id = g.usuario["usuario_id"]
    if usuario_id == actor_id:
        flash("No puedes desactivar ni eliminar tu propia cuenta.", "error")
        return redirect(url_for(destino), 303)

    usuario = consultar("SELECT id, rol FROM usuario WHERE id=%s", (usuario_id,), uno=True)
    if not usuario:
        abort(404)
    conexion = mysql.connection
    conexion.begin()
    try:
        with conexion.cursor() as cursor:
            if usuario["rol"] == "administrador":
                cursor.execute("SELECT id, estado FROM usuario WHERE rol='administrador' ORDER BY id FOR UPDATE")
                if not any(u["id"] == actor_id and u["estado"] == "activo" for u in cursor.fetchall()):
                    raise ValueError("Tu cuenta de administrador ya no está activa.")
            else:
                cursor.execute("SELECT id FROM usuario WHERE id=%s FOR UPDATE", (usuario_id,))
                if not cursor.fetchone():
                    raise ValueError("La cuenta ya no existe.")
            if accion == "estado":
                cursor.execute("UPDATE usuario SET estado=%s WHERE id=%s", (estado, usuario_id))
                mensaje = "Estado actualizado." if cursor.rowcount else "La cuenta ya tenía ese estado."
            else:
                if usuario["rol"] == "paciente":
                    cursor.execute("DELETE FROM paciente WHERE usuario_id=%s", (usuario_id,))
                elif usuario["rol"] == "dermatologo":
                    cursor.execute("SELECT id FROM dermatologo WHERE usuario_id=%s FOR UPDATE", (usuario_id,))
                    perfil = cursor.fetchone()
                    if perfil:
                        cursor.execute("DELETE FROM disponibilidad_dermatologo WHERE dermatologo_id=%s", (perfil["id"],))
                        cursor.execute("DELETE FROM dermatologo_servicio WHERE dermatologo_id=%s", (perfil["id"],))
                        cursor.execute("DELETE FROM dermatologo WHERE id=%s", (perfil["id"],))
                cursor.execute("DELETE FROM usuario WHERE id=%s", (usuario_id,))
                mensaje = "Cuenta eliminada." if cursor.rowcount else "La cuenta ya no existe."
        conexion.commit()
    except (ValueError, IntegrityError) as error:
        conexion.rollback()
        if isinstance(error, IntegrityError) and error.args[0] != 1451:
            raise
        flash("La cuenta tiene citas, seguimientos o asignaciones. Puedes desactivarla para conservar sus registros."
              if isinstance(error, IntegrityError) else str(error), "error")
    except Exception:
        conexion.rollback()
        raise
    else:
        flash(mensaje, "success")
    return redirect(url_for(destino), 303)


@app.route("/administrador/pacientes", methods=["GET", "POST"])
def administrador_pacientes():
    paciente_id = (request.form if request.method == "POST" else request.args).get("id", type=int)
    pacientes = consultar("""
        SELECT p.id, p.tipo_documento, p.numero_documento, p.telefono, p.fecha_nacimiento,
               u.id AS usuario_id, u.nombre, u.apellidos, u.correo, u.estado,
               EXISTS(SELECT 1 FROM cita c JOIN consulta co ON co.cita_id = c.id
                      JOIN diagnostico dg ON dg.consulta_id = co.id JOIN tratamiento t ON t.diagnostico_id = dg.id
                      WHERE c.paciente_id = p.id AND t.estado = 'en_curso') AS en_tratamiento
        FROM paciente p JOIN usuario u ON u.id = p.usuario_id ORDER BY u.apellidos, u.nombre, p.id
    """)
    paciente = next((p for p in pacientes if p["id"] == paciente_id), None)
    if paciente_id and not paciente:
        abort(404)
    formulario = paciente or {}
    if request.method == "POST":
        formulario = request.form
        conexion = mysql.connection
        try:
            datos, nacimiento = datos_personales()
            tipo = request.form.get("tipo_documento", "")
            documento = request.form.get("numero_documento", "").strip().upper()
            if tipo not in {"CURP", "INE", "PASAPORTE", "OTRO"} or not re.fullmatch(r"[A-Z0-9-]{3,64}", documento):
                raise ValueError("Revisa el tipo y número de documento.")
            cambia_clave = not paciente or request.form.get("contrasena") or request.form.get("confirmacion")
            clave = contrasena_nueva() if cambia_clave else None
            conexion.begin()
            with conexion.cursor() as cursor:
                usuario_id = guardar_cuenta(cursor, datos["nombre"], datos["apellidos"], datos["correo"],
                                            clave, "paciente", paciente["usuario_id"] if paciente else None)
                valores = (tipo, documento, nacimiento, datos["telefono"])
                if paciente:
                    cursor.execute("""
                        UPDATE paciente SET tipo_documento=%s, numero_documento=%s, fecha_nacimiento=%s, telefono=%s
                        WHERE id=%s
                    """, (*valores, paciente_id))
                else:
                    cursor.execute("""
                        INSERT INTO paciente (tipo_documento, numero_documento, fecha_nacimiento, telefono, usuario_id)
                        VALUES (%s,%s,%s,%s,%s)
                    """, (*valores, usuario_id))
            conexion.commit()
        except (ValueError, IntegrityError) as error:
            conexion.rollback()
            if isinstance(error, IntegrityError) and error.args[0] != 1062:
                raise
            flash(str(error) if isinstance(error, ValueError) else "El correo o documento ya está registrado.", "error")
        except Exception:
            conexion.rollback()
            raise
        else:
            flash("Paciente guardado.", "success")
            return redirect(url_for("administrador_pacientes"), 303)
    return render_template("administrador/pacientes.html", pacientes=pacientes, paciente_editado=paciente,
                           formulario=formulario, hoy=date.today(),
                           mostrar_formulario=bool(paciente or request.method == "POST" or request.args.get("nuevo")))




@app.route("/administrador/dermatologos", methods=["GET", "POST"])
def administrador_dermatologos():
    dermatologo_id = (request.form if request.method == "POST" else request.args).get("id", type=int)
    dermatologo = None
    if dermatologo_id:
        dermatologo = consultar("""
            SELECT d.*, u.nombre, u.apellidos, u.correo, u.estado FROM dermatologo d
            JOIN usuario u ON u.id = d.usuario_id WHERE d.id = %s
        """, (dermatologo_id,), uno=True)
        if not dermatologo:
            abort(404)
    formulario = dermatologo or {}
    if request.method == "POST":
        accion = request.form.get("accion")
        conexion = mysql.connection
        try:
            with conexion.cursor() as cursor:
                if accion == "guardar":
                    campos = [request.form.get(campo, "").strip() for campo in
                              ("nombre", "apellidos", "correo", "cedula", "especialidad", "telefono")]
                    nombre, apellidos, correo, cedula, especialidad, telefono = campos
                    if not all(1 <= len(v) <= limite for v, limite in zip(campos, (100, 150, 254, 40, 120, 25))):
                        raise ValueError("Completa los datos del dermatólogo.")
                    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", correo) or not telefono_valido(telefono):
                        raise ValueError("Revisa el correo y el teléfono.")
                    clave = contrasena_nueva() if not dermatologo or request.form.get("contrasena") or request.form.get("confirmacion") else None
                    conexion.begin()
                    usuario_id = guardar_cuenta(cursor, nombre, apellidos, correo.lower(), clave, "dermatologo",
                                                dermatologo["usuario_id"] if dermatologo else None)
                    if dermatologo:
                        cursor.execute("""
                            UPDATE dermatologo SET cedula_profesional=%s, especialidad=%s, telefono_profesional=%s WHERE id=%s
                        """, (cedula, especialidad, telefono, dermatologo_id))
                    else:
                        cursor.execute("""
                            INSERT INTO dermatologo (usuario_id, cedula_profesional, especialidad, telefono_profesional)
                            VALUES (%s,%s,%s,%s)
                        """, (usuario_id, cedula, especialidad, telefono))
                        dermatologo_id = cursor.lastrowid
                    conexion.commit()
                elif accion == "servicio" and dermatologo:
                    servicio_id = request.form.get("servicio_id", type=int)
                    cursor.execute("""
                        INSERT INTO dermatologo_servicio (dermatologo_id, servicio_id)
                        SELECT %s, id FROM servicio WHERE id=%s AND estado='activo'
                    """, (dermatologo_id, servicio_id))
                    if not cursor.rowcount:
                        raise ValueError("Selecciona un servicio activo.")
                elif accion == "quitar_servicio" and dermatologo:
                    cursor.execute("DELETE FROM dermatologo_servicio WHERE dermatologo_id=%s AND servicio_id=%s",
                                   (dermatologo_id, request.form.get("servicio_id", type=int)))
                    if not cursor.rowcount:
                        raise ValueError("Ese servicio ya no está asignado.")
                elif accion in {"agregar_horario", "quitar_horario"} and dermatologo:
                    editar_horario(cursor, accion, dermatologo_id=dermatologo_id)
                else:
                    abort(400)
        except (ValueError, IntegrityError) as error:
            conexion.rollback()
            if isinstance(error, IntegrityError) and error.args[0] not in {1062, 1451}:
                raise
            if isinstance(error, ValueError):
                mensaje = str(error)
            elif error.args[0] == 1451:
                mensaje = "El servicio está vinculado a citas y debe conservarse."
            else:
                mensaje = "El correo, cédula, servicio u horario ya está registrado."
            flash(mensaje, "error")
            if accion == "guardar":
                formulario = request.form
        except Exception:
            conexion.rollback()
            raise
        else:
            flash("Cambios guardados.", "success")
            return redirect(url_for("administrador_dermatologos", id=dermatologo_id), 303)
    lista = consultar("""
        SELECT d.id, d.especialidad, d.cedula_profesional, u.nombre, u.apellidos, u.estado
        FROM dermatologo d JOIN usuario u ON u.id = d.usuario_id ORDER BY u.apellidos, u.nombre
    """)
    asignados = consultar("""
        SELECT s.id, s.nombre, s.estado FROM dermatologo_servicio ds
        JOIN servicio s ON s.id=ds.servicio_id WHERE ds.dermatologo_id=%s ORDER BY s.nombre
    """, (dermatologo_id,)) if dermatologo else []
    horarios = consultar("""
        SELECT id, dia_semana, LEFT(hora_inicio,5) AS inicio, LEFT(hora_fin,5) AS fin
        FROM disponibilidad_dermatologo WHERE dermatologo_id=%s ORDER BY dia_semana, hora_inicio
    """, (dermatologo_id,)) if dermatologo else []
    return render_template("administrador/dermatologos.html", dermatologos=lista, dermatologo=dermatologo, formulario=formulario,
                           servicios=servicios() if dermatologo else [], asignados=asignados, horarios=horarios)


@app.route("/administrador/servicios", methods=["GET", "POST"])
def administrador_servicios():
    servicio_id = (request.form if request.method == "POST" else request.args).get("id", type=int)
    catalogo = consultar("SELECT * FROM servicio ORDER BY nombre")
    seleccionado = next((s for s in catalogo if s["id"] == servicio_id), None)
    if servicio_id and not seleccionado:
        abort(404)
    if request.method == "POST":
        nombre = request.form.get("nombre", "").strip()
        descripcion = request.form.get("descripcion", "").strip()
        duracion = request.form.get("duracion", type=int)
        precio = request.form.get("precio", "").strip()
        estado = request.form.get("estado")
        try:
            if not (1 <= len(nombre) <= 120 and len(descripcion) <= 2000 and duracion and 1 <= duracion <= 1440
                    and re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?", precio) and estado in {"activo", "inactivo"}):
                raise ValueError("Revisa el nombre, la duración, el precio y el estado.")
            pesos, _, centavos = precio.partition(".")
            valores = nombre, descripcion or None, duracion, int(pesos) * 100 + int(centavos.ljust(2, "0")), estado
            with mysql.connection.cursor() as cursor:
                if servicio_id:
                    cursor.execute("""
                        UPDATE servicio SET nombre=%s, descripcion=%s, duracion_minutos=%s, precio_centavos=%s, estado=%s WHERE id=%s
                    """, (*valores, servicio_id))
                else:
                    cursor.execute("""
                        INSERT INTO servicio (nombre, descripcion, duracion_minutos, precio_centavos, estado) VALUES (%s,%s,%s,%s,%s)
                    """, valores)
        except (ValueError, IntegrityError) as error:
            if isinstance(error, IntegrityError) and error.args[0] != 1062:
                raise
            flash(str(error) if isinstance(error, ValueError) else "Ya existe un servicio con ese nombre.", "error")
        else:
            flash("Servicio guardado.", "success")
            return redirect(url_for("administrador_servicios"), 303)
    formulario = {}
    if request.method == "POST":
        formulario = request.form
    elif seleccionado:
        formulario = dict(seleccionado, duracion=seleccionado["duracion_minutos"],
                          precio=f'{seleccionado["precio_centavos"] / 100:.2f}')
    return render_template("administrador/servicios.html", servicios=catalogo, servicio=seleccionado,
                           formulario=formulario)


DIAS_SEMANA = ("Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo")
app.jinja_env.globals.update(dias_semana=DIAS_SEMANA)


def editar_horario(cursor, accion, *, clinica_id=None, dermatologo_id=None):
    if clinica_id:
        tabla, columna, inicio, fin, entidad_id = "horario_clinica", "clinica_id", "hora_apertura", "hora_cierre", clinica_id
        entidad = "clinica"
    else:
        tabla, columna, inicio, fin, entidad_id = "disponibilidad_dermatologo", "dermatologo_id", "hora_inicio", "hora_fin", dermatologo_id
        entidad = "dermatologo"
    if accion == "quitar_horario":
        cursor.execute(f"DELETE FROM {tabla} WHERE id=%s AND {columna}=%s",
                       (request.form.get("horario_id", type=int), entidad_id))
        if not cursor.rowcount:
            raise ValueError("Ese horario ya no existe.")
        return
    dia = request.form.get("dia", type=int)
    desde = request.form.get("inicio", "")
    hasta = request.form.get("fin", "")
    if not dia or not 1 <= dia <= 7 or not all(re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", h)
                                               for h in (desde, hasta)) or desde >= hasta:
        raise ValueError("Selecciona un día y un horario de inicio anterior al de cierre.")
    conexion = mysql.connection
    conexion.begin()
    try:
        cursor.execute(f"SELECT id FROM {entidad} WHERE id=%s FOR UPDATE", (entidad_id,))
        if not cursor.fetchone():
            raise ValueError("El registro del horario ya no existe.")
        cursor.execute(f"""
            SELECT id FROM {tabla} WHERE {columna}=%s AND dia_semana=%s AND {inicio}<%s AND {fin}>%s LIMIT 1
        """, (entidad_id, dia, hasta, desde))
        if cursor.fetchone():
            raise ValueError("El horario se cruza con otro del mismo día.")
        cursor.execute(f"INSERT INTO {tabla} ({columna}, dia_semana, {inicio}, {fin}) VALUES (%s,%s,%s,%s)",
                       (entidad_id, dia, desde, hasta))
        conexion.commit()
    except Exception:
        conexion.rollback()
        raise


@app.route("/administrador/configuracion", methods=["GET", "POST"])
def administrador_configuracion():
    clinicas = consultar("SELECT * FROM clinica ORDER BY nombre")
    clinica_id = (request.form if request.method == "POST" else request.args).get("id", type=int)
    clinica = next((c for c in clinicas if c["id"] == clinica_id), None)
    if clinica_id and not clinica:
        abort(404)
    formulario = clinica or {}
    if request.method == "POST":
        accion = request.form.get("accion")
        try:
            with mysql.connection.cursor() as cursor:
                if accion == "guardar":
                    campos = [request.form.get(campo, "").strip() for campo in
                              ("nombre", "direccion", "telefono", "correo", "zona_horaria")]
                    nombre, direccion, telefono, correo, zona = campos
                    if not all(1 <= len(v) <= limite for v, limite in zip(campos, (150, 255, 25, 254, 64))):
                        raise ValueError("Completa los datos de la clínica.")
                    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", correo) or not telefono_valido(telefono):
                        raise ValueError("Revisa el correo y el teléfono.")
                    ZoneInfo(zona)
                    if clinica:
                        cursor.execute("""
                            UPDATE clinica SET nombre=%s, direccion=%s, telefono=%s, correo=%s, zona_horaria=%s WHERE id=%s
                        """, (*campos, clinica_id))
                    else:
                        cursor.execute("INSERT INTO clinica (nombre, direccion, telefono, correo, zona_horaria) VALUES (%s,%s,%s,%s,%s)", campos)
                        clinica_id = cursor.lastrowid
                elif accion in {"agregar_horario", "quitar_horario"} and clinica:
                    editar_horario(cursor, accion, clinica_id=clinica_id)
                else:
                    abort(400)
        except ZoneInfoNotFoundError:
            flash("Ingresa una zona horaria válida, por ejemplo America/Mexico_City.", "error")
        except (ValueError, IntegrityError) as error:
            flash(str(error) if isinstance(error, ValueError) else "Ya existe un horario con ese inicio.", "error")
        else:
            flash("Cambios guardados.", "success")
            return redirect(url_for("administrador_configuracion", id=clinica_id), 303)
        if accion == "guardar":
            formulario = request.form
    horarios = consultar("""
        SELECT id, dia_semana, LEFT(hora_apertura,5) AS inicio, LEFT(hora_cierre,5) AS fin
        FROM horario_clinica WHERE clinica_id=%s ORDER BY dia_semana, hora_apertura
    """, (clinica_id,)) if clinica else []
    return render_template("administrador/configuracion.html", clinicas=clinicas, clinica=clinica,
                           horarios=horarios, formulario=formulario)


@app.route("/administrador/citas", methods=["GET", "POST"])
def administrador_citas():
    if request.method == "POST":
        cita_id = request.form.get("cita_id", type=int)
        estado = request.form.get("estado")
        motivo = request.form.get("motivo", "").strip()
        if not cita_id or estado not in {"confirmada", "cancelada", "no_asistio", "completada"}:
            abort(400)
        cita = consultar("SELECT * FROM cita WHERE id=%s", (cita_id,), uno=True)
        if not cita:
            abort(404)
        conexion = mysql.connection
        conexion.begin()
        try:
            consultar("SELECT id FROM paciente WHERE id=%s FOR UPDATE", (cita["paciente_id"],), uno=True)
            profesional_id = request.form.get("dermatologo_id", cita["dermatologo_id"], type=int)
            if estado == "confirmada":
                consultar("SELECT id FROM dermatologo WHERE id=%s FOR UPDATE", (profesional_id,), uno=True)
            cita = consultar("SELECT * FROM cita WHERE id=%s FOR UPDATE", (cita_id,), uno=True)
            ahora = datetime.now(timezone.utc).replace(tzinfo=None)
            if cita["estado"] not in {"pendiente", "confirmada"}:
                raise ValueError("La cita ya tiene un estado final.")
            if estado == "confirmada":
                if cita["estado"] != "pendiente" or cita["inicio"] <= ahora:
                    raise ValueError("Solo se pueden confirmar citas pendientes y futuras.")
                habilitado = consultar("""
                    SELECT 1 FROM dermatologo_servicio ds JOIN dermatologo d ON d.id=ds.dermatologo_id
                    JOIN usuario u ON u.id=d.usuario_id JOIN servicio s ON s.id=ds.servicio_id
                    WHERE d.id=%s AND s.id=%s AND u.estado='activo' AND s.estado='activo'
                """, (profesional_id, cita["servicio_id"]), uno=True)
                if not habilitado:
                    raise ValueError("Selecciona un dermatólogo activo que ofrezca el servicio.")
                clinica = consultar("SELECT id, zona_horaria FROM clinica WHERE id=%s", (cita["clinica_id"],), uno=True)
                local = cita["inicio"].replace(tzinfo=timezone.utc).astimezone(ZoneInfo(clinica["zona_horaria"]))
                duracion = (cita["fin"] - cita["inicio"]) // timedelta(minutes=1)
                horarios = disponibilidad({"duracion_minutos": duracion}, profesional_id, clinica, local.date(),
                                          cita_id, paciente_id=cita["paciente_id"])
                if (cita["inicio"], cita["fin"]) not in horarios.values():
                    raise ValueError("El profesional ya no está disponible para ese horario.")
            elif estado == "cancelada":
                if not 1 <= len(motivo) <= 500:
                    raise ValueError("Escribe el motivo de cancelación.")
            else:
                if cita["estado"] != "confirmada" or cita["inicio"] > ahora:
                    raise ValueError("La cita debe haber comenzado y estar confirmada.")
                consulta = consultar("SELECT id FROM consulta WHERE cita_id=%s", (cita_id,), uno=True)
                if estado == "completada" and not consulta:
                    raise ValueError("La consulta debe estar registrada para completar la cita.")
                if estado == "no_asistio" and (consulta or cita["fin"] > ahora):
                    raise ValueError("La cita debe haber terminado sin una consulta registrada.")
            with conexion.cursor() as cursor:
                cursor.execute("""
                    UPDATE cita SET estado=%s, dermatologo_id=%s, motivo_cancelacion=%s WHERE id=%s
                """, (estado, profesional_id if estado == "confirmada" else cita["dermatologo_id"],
                      motivo if estado == "cancelada" else None, cita_id))
            conexion.commit()
        except ValueError as error:
            conexion.rollback()
            flash(str(error), "error")
        except Exception:
            conexion.rollback()
            raise
        else:
            flash("Cita actualizada.", "success")
        return redirect(url_for("administrador_citas", _anchor=f"cita-{cita_id}"), 303)

    filtro = request.args.get("estado", "")
    lista = consultar("""
        SELECT c.*, s.nombre AS servicio, cl.nombre AS clinica, cl.zona_horaria,
               CONCAT_WS(' ', pu.nombre, pu.apellidos) AS paciente,
               CONCAT_WS(' ', du.nombre, du.apellidos) AS profesional
        FROM cita c JOIN paciente p ON p.id=c.paciente_id JOIN usuario pu ON pu.id=p.usuario_id
        JOIN servicio s ON s.id=c.servicio_id JOIN clinica cl ON cl.id=c.clinica_id
        LEFT JOIN dermatologo d ON d.id=c.dermatologo_id LEFT JOIN usuario du ON du.id=d.usuario_id
        WHERE (%s='' OR c.estado=%s) ORDER BY c.inicio DESC, c.id DESC
    """, (filtro, filtro))
    ahora = datetime.now(timezone.utc).replace(tzinfo=None)
    for cita in lista:
        cita["local"] = cita["inicio"].replace(tzinfo=timezone.utc).astimezone(ZoneInfo(cita["zona_horaria"]))
        cita["futura"] = cita["inicio"] > ahora
        cita["termino"] = cita["fin"] <= ahora
    profesionales = consultar("""
        SELECT ds.servicio_id, d.id, CONCAT_WS(' ', u.nombre, u.apellidos) AS nombre
        FROM dermatologo_servicio ds JOIN dermatologo d ON d.id=ds.dermatologo_id
        JOIN usuario u ON u.id=d.usuario_id WHERE u.estado='activo' ORDER BY u.nombre, u.apellidos
    """)
    return render_template("administrador/citas.html", citas=lista, filtro=filtro, profesionales=profesionales)


@app.get("/administrador/reportes")
def administrador_reportes():
    resumen = consultar("""
        SELECT COUNT(*) AS total, COALESCE(SUM(estado='completada'),0) AS completadas,
               COALESCE(SUM(estado='cancelada'),0) AS canceladas,
               COALESCE(SUM(estado='no_asistio'),0) AS ausencias FROM cita
    """, uno=True)
    servicios_reportados = consultar("""
        SELECT s.nombre, COUNT(*) AS total FROM cita c JOIN servicio s ON s.id=c.servicio_id
        GROUP BY s.id, s.nombre ORDER BY total DESC, s.nombre
    """)
    return render_template("administrador/reportes.html", resumen=resumen, servicios=servicios_reportados)
