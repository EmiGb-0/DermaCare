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
    if not (privada or administrativa or endpoint in {"login", "register", "logout"}):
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
                   p.id, p.telefono, p.fecha_nacimiento
            FROM usuario u LEFT JOIN paciente p ON p.usuario_id = u.id
            WHERE u.id = %s AND u.estado = 'activo'
        """, (session["id"],), uno=True)
        if g.usuario and g.usuario["rol"] == "paciente" and g.usuario["id"]:
            g.paciente = g.usuario
    if administrativa:
        if not g.usuario:
            return redirect(url_for("login"))
        if g.usuario["rol"] != "administrador":
            abort(403)
    if privada and g.paciente is None:
        return redirect(url_for("login"))


@app.after_request
def evitar_cache_privada(response):
    endpoint = request.endpoint or ""
    if (endpoint in {"login", "register", "logout"} or endpoint.startswith("administrador_")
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
                WHERE u.correo = %s AND u.estado = 'activo'
                  AND (u.rol = 'administrador' OR (u.rol = 'paciente' AND p.id IS NOT NULL))
            """, (correo,), uno=True)
        if usuario and check_password_hash(usuario["hash_contrasena"], contrasena):
            session.clear()
            session["id"] = usuario["id"]
            destino = "administrador_dashboard" if usuario["rol"] == "administrador" else "paciente_inicio"
            return redirect(url_for(destino), 303)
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


@app.route("/administrador/usuarios", methods=["GET", "POST"])
def administrador_usuarios():
    if request.method == "POST":
        usuario_id = request.form.get("usuario_id", type=int)
        estado = request.form.get("estado")
        if estado not in {"activo", "inactivo"} or not usuario_id:
            abort(400)
        with mysql.connection.cursor() as cursor:
            cursor.execute("UPDATE usuario SET estado = %s WHERE id = %s AND rol <> 'administrador'", (estado, usuario_id))
            actualizado = cursor.rowcount == 1
        flash("Estado actualizado." if actualizado else "No hay cambios en esta cuenta.",
              "success" if actualizado else "info")
        destino = "administrador_pacientes" if request.form.get("volver") == "pacientes" else "administrador_usuarios"
        return redirect(url_for(destino), 303)
    usuarios = consultar("SELECT id, nombre, apellidos, correo, rol, estado, fecha_registro FROM usuario ORDER BY id DESC")
    return render_template("administrador/usuarios.html", usuarios=usuarios)


@app.get("/administrador/pacientes")
def administrador_pacientes():
    pacientes = consultar("""
        SELECT p.id, p.tipo_documento, p.numero_documento, p.telefono,
               u.id AS usuario_id, u.nombre, u.apellidos, u.correo, u.estado,
               EXISTS(SELECT 1 FROM cita c JOIN consulta co ON co.cita_id = c.id
                      JOIN diagnostico dg ON dg.consulta_id = co.id JOIN tratamiento t ON t.diagnostico_id = dg.id
                      WHERE c.paciente_id = p.id AND t.estado = 'en_curso') AS en_tratamiento
        FROM paciente p JOIN usuario u ON u.id = p.usuario_id ORDER BY u.apellidos, u.nombre, p.id
    """)
    return render_template("administrador/pacientes.html", pacientes=pacientes)


@app.route("/administrador/dermatologos", methods=["GET", "POST"])
def administrador_dermatologos():
    dermatologo_id = request.values.get("id", type=int)
    dermatologo = None
    if dermatologo_id:
        dermatologo = consultar("""
            SELECT d.*, u.nombre, u.apellidos, u.correo FROM dermatologo d
            JOIN usuario u ON u.id = d.usuario_id WHERE d.id = %s
        """, (dermatologo_id,), uno=True)
        if not dermatologo:
            abort(404)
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
                    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", correo) or not re.fullmatch(r"\+?[0-9 ()-]{10,25}", telefono):
                        raise ValueError("Revisa el correo y el teléfono.")
                    clave = contrasena_nueva() if not dermatologo or request.form.get("contrasena") or request.form.get("confirmacion") else None
                    conexion.begin()
                    if dermatologo:
                        cursor.execute("""
                            UPDATE usuario SET nombre=%s, apellidos=%s, correo=%s,
                                hash_contrasena=COALESCE(%s, hash_contrasena) WHERE id=%s
                        """, (nombre, apellidos, correo, clave, dermatologo["usuario_id"]))
                        cursor.execute("""
                            UPDATE dermatologo SET cedula_profesional=%s, especialidad=%s, telefono_profesional=%s WHERE id=%s
                        """, (cedula, especialidad, telefono, dermatologo_id))
                    else:
                        cursor.execute("""
                            INSERT INTO usuario (nombre, apellidos, correo, hash_contrasena, rol)
                            VALUES (%s,%s,%s,%s,'dermatologo')
                        """, (nombre, apellidos, correo, clave))
                        cursor.execute("""
                            INSERT INTO dermatologo (usuario_id, cedula_profesional, especialidad, telefono_profesional)
                            VALUES (%s,%s,%s,%s)
                        """, (cursor.lastrowid, cedula, especialidad, telefono))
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
                elif accion in {"agregar_horario", "quitar_horario"} and dermatologo:
                    editar_horario(cursor, accion, dermatologo_id=dermatologo_id)
                else:
                    abort(400)
            flash("Cambios guardados.", "success")
        except (ValueError, IntegrityError) as error:
            conexion.rollback()
            flash(str(error) if isinstance(error, ValueError) else "El correo, cédula, servicio u horario ya está registrado.", "error")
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
    return render_template("administrador/dermatologos.html", dermatologos=lista, dermatologo=dermatologo,
                           servicios=servicios() if dermatologo else [], asignados=asignados, horarios=horarios)


@app.route("/administrador/servicios", methods=["GET", "POST"])
def administrador_servicios():
    servicio_id = request.values.get("id", type=int)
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
            flash("Servicio guardado.", "success")
        except (ValueError, IntegrityError) as error:
            flash(str(error) if isinstance(error, ValueError) else "Ya existe un servicio con ese nombre.", "error")
        return redirect(url_for("administrador_servicios"), 303)
    catalogo = consultar("SELECT * FROM servicio ORDER BY nombre")
    seleccionado = next((s for s in catalogo if s["id"] == servicio_id), None)
    if servicio_id and not seleccionado:
        abort(404)
    return render_template("administrador/servicios.html", servicios=catalogo, servicio=seleccionado)


DIAS_SEMANA = ("Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo")
app.jinja_env.globals.update(dias_semana=DIAS_SEMANA)


def editar_horario(cursor, accion, *, clinica_id=None, dermatologo_id=None):
    if clinica_id:
        tabla, columna, inicio, fin, entidad_id = "horario_clinica", "clinica_id", "hora_apertura", "hora_cierre", clinica_id
    else:
        tabla, columna, inicio, fin, entidad_id = "disponibilidad_dermatologo", "dermatologo_id", "hora_inicio", "hora_fin", dermatologo_id
    if accion == "quitar_horario":
        cursor.execute(f"DELETE FROM {tabla} WHERE id=%s AND {columna}=%s",
                       (request.form.get("horario_id", type=int), entidad_id))
        return
    dia = request.form.get("dia", type=int)
    desde = request.form.get("inicio", "")
    hasta = request.form.get("fin", "")
    if not dia or not 1 <= dia <= 7 or not all(re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", h)
                                               for h in (desde, hasta)) or desde >= hasta:
        raise ValueError("Selecciona un día y un horario de inicio anterior al de cierre.")
    cursor.execute(f"INSERT INTO {tabla} ({columna}, dia_semana, {inicio}, {fin}) VALUES (%s,%s,%s,%s)",
                   (entidad_id, dia, desde, hasta))


@app.route("/administrador/configuracion", methods=["GET", "POST"])
def administrador_configuracion():
    clinicas = consultar("SELECT * FROM clinica ORDER BY nombre")
    clinica_id = request.values.get("id", type=int)
    clinica = next((c for c in clinicas if c["id"] == clinica_id), None)
    if clinica_id and not clinica:
        abort(404)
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
                    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", correo) or not re.fullmatch(r"\+?[0-9 ()-]{10,25}", telefono):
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
            flash("Cambios guardados.", "success")
        except ZoneInfoNotFoundError:
            flash("Ingresa una zona horaria válida, por ejemplo America/Mexico_City.", "error")
        except (ValueError, IntegrityError) as error:
            flash(str(error) if isinstance(error, ValueError) else "Ya existe un horario con ese inicio.", "error")
        return redirect(url_for("administrador_configuracion", id=clinica_id), 303)
    horarios = consultar("""
        SELECT id, dia_semana, LEFT(hora_apertura,5) AS inicio, LEFT(hora_cierre,5) AS fin
        FROM horario_clinica WHERE clinica_id=%s ORDER BY dia_semana, hora_apertura
    """, (clinica_id,)) if clinica else []
    return render_template("administrador/configuracion.html", clinicas=clinicas, clinica=clinica, horarios=horarios)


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
