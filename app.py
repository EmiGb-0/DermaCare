from datetime import date, datetime, time, timedelta, timezone
import os
from pathlib import Path
import re
from secrets import compare_digest, token_urlsafe
from zoneinfo import ZoneInfo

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
def cargar_paciente():
    endpoint = request.endpoint or ""
    privada = endpoint.startswith("paciente_") and endpoint != "paciente_icono"
    if not privada and endpoint not in {"login", "register", "logout"}:
        return
    if not app.secret_key:
        abort(503, description="Configura DERMACARE_SECRET_KEY.")
    if request.method == "POST":
        token = session.get("_csrf")
        if not token or not compare_digest(token.encode(), request.form.get("_csrf", "").encode()):
            abort(400, description="El formulario caducó. Recarga la página.")
    g.paciente = None
    if session.get("id"):
        g.paciente = consultar("""
            SELECT p.id, p.usuario_id, p.telefono, p.fecha_nacimiento, u.nombre, u.apellidos, u.correo, u.hash_contrasena
            FROM paciente p JOIN usuario u ON u.id = p.usuario_id
            WHERE u.id = %s AND u.rol = 'paciente' AND u.estado = 'activo'
        """, (session["id"],), uno=True)
    if privada and g.paciente is None:
        return redirect(url_for("login"))


@app.after_request
def evitar_cache_privada(response):
    endpoint = request.endpoint or ""
    if endpoint in {"login", "register", "logout"} or (endpoint.startswith("paciente_") and endpoint != "paciente_icono"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.errorhandler(OperationalError)
def error_mysql(error):
    app.logger.error("Error MySQL %s", error.args[0])
    return "No se pudo completar la operación con MySQL.", 503


@app.route("/", methods=["GET", "POST"])
@app.route("/login", methods=["GET", "POST"])
def login():
    if g.paciente:
        return redirect(url_for("paciente_inicio"))
    if request.method == "POST":
        correo = request.form.get("correo", "").strip()
        contrasena = request.form.get("contrasena", "")
        usuario = None
        if 1 <= len(correo) <= 254 and 1 <= len(contrasena) <= 128:
            usuario = consultar("""
                SELECT u.id, u.hash_contrasena FROM usuario u JOIN paciente p ON p.usuario_id = u.id
                WHERE u.correo = %s AND u.rol = 'paciente' AND u.estado = 'activo'
            """, (correo,), uno=True)
        if usuario and check_password_hash(usuario["hash_contrasena"], contrasena):
            session.clear()
            session["id"] = usuario["id"]
            return redirect(url_for("paciente_inicio"), 303)
        flash("Correo o contraseña incorrectos.", "error")
    return render_template("login.html")


def datos_personales():
    campos = ("nombre", "apellidos", "correo", "telefono", "fecha_nacimiento")
    datos = {campo: request.form.get(campo, "").strip() for campo in campos}
    try:
        nacimiento = date.fromisoformat(datos["fecha_nacimiento"])
    except ValueError:
        nacimiento = None
    if not (1 <= len(datos["nombre"]) <= 100 and 1 <= len(datos["apellidos"]) <= 150
            and len(datos["correo"]) <= 254 and re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", datos["correo"])
            and re.fullmatch(r"\+?[0-9 ()-]{10,25}", datos["telefono"])
            and 10 <= len(re.sub(r"[^0-9]", "", datos["telefono"])) <= 15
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


def disponibilidad(servicio, profesional_id, clinica, dia, cita_id):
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
    """, (profesional_id, g.paciente["id"], cita_id or 0, utc(medianoche + timedelta(days=1)), utc(medianoche)))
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


#Dermatologo 
@app.get("/dermatologo")
def dermatologo_dashboard():
    return render_template("dermatologo/dashboard.html")

@app.get("/dermatologo/citas")
def dermatologo_citas():
    return render_template("dermatologo/citas.html")

@app.get("/dermatologo/pacientes")
def dermatologo_pacientes():
    return render_template("dermatologo/pacientes.html")

@app.get("/dermatologo/historial")
def dermatologo_historial():
    return render_template("dermatologo/historial.html")

@app.get("/dermatologo/consulta")
def dermatologo_consulta():
    return render_template("dermatologo/consulta.html")

@app.get("/dermatologo/diagnosticos")
def dermatologo_diagnosticos():
    return render_template("dermatologo/diagnosticos.html")

@app.get("/dermatologo/seguimiento")
def dermatologo_seguimiento():
    return render_template("dermatologo/seguimiento.html")

# Administrador
@app.get("/administrador")
def administrador_dashboard():
    return render_template("administrador/dashboard.html")


@app.get("/administrador/usuarios")
def administrador_usuarios():
    return render_template("administrador/usuarios.html")


@app.get("/administrador/pacientes")
def administrador_pacientes():
    return render_template("administrador/pacientes.html")


@app.get("/administrador/dermatologos")
def administrador_dermatologos():
    return render_template("administrador/dermatologos.html")


@app.get("/administrador/citas")
def administrador_citas():
    return render_template("administrador/citas.html")


@app.get("/administrador/servicios")
def administrador_servicios():
    return render_template("administrador/servicios.html")


@app.get("/administrador/reportes")
def administrador_reportes():
    return render_template("administrador/reportes.html")


@app.get("/administrador/configuracion")
def administrador_configuracion():
    return render_template("administrador/configuracion.html")
