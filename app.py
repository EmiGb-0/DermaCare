from datetime import date, datetime, time, timedelta, timezone
from email.message import EmailMessage
from io import BytesIO
import os
from pathlib import Path
import re
from secrets import compare_digest, token_urlsafe
import smtplib
import ssl
from unicodedata import combining, normalize
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import click
from flask import Flask, abort, flash, g, redirect, render_template, request, send_file, send_from_directory, session, url_for
from flask_mysqldb import MySQL
from MySQLdb import IntegrityError, OperationalError
from PIL import Image, ImageOps, UnidentifiedImageError
from werkzeug.exceptions import RequestEntityTooLarge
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
           "finalizado": "Finalizado", "suspendido": "Suspendido", "programado": "Programado",
           "vencido": "Vencido"}


def consultar(sql, datos=(), uno=False):
    with mysql.connection.cursor() as cursor:
        cursor.execute(sql, datos)
        return cursor.fetchone() if uno else cursor.fetchall()


def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = token_urlsafe(32)
    return session["_csrf"]


app.jinja_env.globals.update(csrf_token=csrf_token, estados=ESTADOS)
INICIOS = {"paciente": "paciente_inicio", "dermatologo": "dermatologo_dashboard",
           "administrador": "administrador_dashboard"}
ZONA_CLINICA = ZoneInfo("America/Mexico_City")
LIMITE_FOTO = 5 * 1024 * 1024


def paginar(filas, por_pagina=12):
    total = len(filas)
    paginas = max(1, (total + por_pagina - 1) // por_pagina)
    pagina = min(paginas, max(1, request.args.get("pagina", 1, type=int)))
    inicio = (pagina - 1) * por_pagina
    return filas[inicio:inicio + por_pagina], {"pagina": pagina, "paginas": paginas, "total": total}


def url_pagina(pagina):
    argumentos = request.view_args.copy() if request.view_args else {}
    argumentos.update(request.args.to_dict())
    argumentos["pagina"] = pagina
    return url_for(request.endpoint, **argumentos)


def rango_listado():
    try:
        desde = date.fromisoformat(request.args["desde"]) if request.args.get("desde") else None
        hasta = date.fromisoformat(request.args["hasta"]) if request.args.get("hasta") else None
        if desde and hasta and desde > hasta:
            raise ValueError
    except ValueError:
        flash("Elige un rango de fechas válido.", "error")
        return None, None
    return desde, hasta


def filtrar_texto(filas, *campos):
    def normalizar(valor):
        return "".join(letra for letra in normalize("NFD", str(valor or "").casefold()) if not combining(letra))

    palabras = normalizar(request.args.get("q", "").strip()[:100]).split()
    if not palabras:
        return filas
    return [fila for fila in filas
            if all(palabra in normalizar(" ".join(str(fila.get(campo) or "") for campo in campos))
                   for palabra in palabras)]


def filtrar_citas(filas, *campos):
    desde, hasta = rango_listado()
    return [cita for cita in filtrar_texto(filas, *campos)
            if (not desde or cita["local"].date() >= desde) and (not hasta or cita["local"].date() <= hasta)]


def intervalo_utc(desde, hasta):
    return tuple(datetime.combine(dia, time.min, tzinfo=ZONA_CLINICA)
                 .astimezone(timezone.utc).replace(tzinfo=None) for dia in (desde, hasta))


app.jinja_env.globals["url_pagina"] = url_pagina


@app.before_request
def cargar_sesion():
    endpoint = request.endpoint or ""
    privada = endpoint.startswith("paciente_") and endpoint != "paciente_icono"
    administrativa = endpoint.startswith("administrador_")
    clinica = endpoint.startswith("dermatologo_")
    cuenta = endpoint in {"mi_cuenta", "mis_avisos"}
    if not (privada or administrativa or clinica or cuenta or endpoint in {"login", "register", "logout"}):
        return
    if not app.secret_key:
        abort(503, description="Configura DERMACARE_SECRET_KEY.")
    if request.method == "POST":
        if endpoint == "dermatologo_seguimiento":
            request.max_content_length = LIMITE_FOTO + 64 * 1024
        token = session.get("_csrf")
        if not token or not compare_digest(token.encode(), request.form.get("_csrf", "").encode()):
            abort(400, description="El formulario caducó. Recarga la página.")
    g.paciente = None
    g.usuario = None
    if session.get("id"):
        g.usuario = consultar("""
            SELECT u.id AS usuario_id, u.nombre, u.apellidos, u.rol, u.correo, u.hash_contrasena,
                   p.id, p.telefono, p.fecha_nacimiento, d.id AS dermatologo_id, d.telefono_profesional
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
    if cuenta and not g.usuario:
        return redirect(url_for("login"))


@app.after_request
def evitar_cache_privada(response):
    endpoint = request.endpoint or ""
    if (endpoint in {"login", "register", "logout", "mi_cuenta", "mis_avisos"} or endpoint.startswith(("administrador_", "dermatologo_"))
            or (endpoint.startswith("paciente_") and endpoint != "paciente_icono")):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.errorhandler(OperationalError)
def error_mysql(error):
    app.logger.error("Error MySQL %s", error.args[0])
    return "No se pudo completar la operación con MySQL.", 503


@app.errorhandler(RequestEntityTooLarge)
def archivo_demasiado_grande(error):
    if request.endpoint == "dermatologo_seguimiento" and session.get("id"):
        flash("La fotografía no puede exceder 5 MB.", "error")
        return redirect(url_for("dermatologo_seguimiento", tratamiento=request.args.get("tratamiento", type=int)), 303)
    return error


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
            destino = INICIOS[usuario["rol"]]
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


def guardar_preferencias(cursor, usuario_id, activo, telefono=None):
    cursor.execute("""
        INSERT INTO cuenta_preferencia (usuario_id, avisos_correo, telefono) VALUES (%s,%s,%s)
        ON DUPLICATE KEY UPDATE avisos_correo=VALUES(avisos_correo), telefono=VALUES(telefono)
    """, (usuario_id, activo, telefono))


def aviso_cita(cursor, cita_id, mensaje, *, incluir_admin=False, doctor_anterior=None):
    cursor.execute("""
        INSERT INTO aviso (usuario_id,mensaje,fecha,estado_correo)
        SELECT u.id,%s,UTC_TIMESTAMP(),IF(cp.avisos_correo,'pendiente','omitido')
        FROM cita c JOIN paciente p ON p.id=c.paciente_id
        LEFT JOIN dermatologo d ON d.id=c.dermatologo_id
        LEFT JOIN dermatologo anterior ON anterior.id=%s
        JOIN usuario u ON (u.id IN (p.usuario_id,d.usuario_id,anterior.usuario_id)
                           OR (%s AND u.rol='administrador'))
        LEFT JOIN cuenta_preferencia cp ON cp.usuario_id=u.id
        WHERE c.id=%s AND u.estado='activo' AND u.id<>%s
    """, (mensaje, doctor_anterior, incluir_admin, cita_id, g.usuario["usuario_id"]))


@app.route("/mi-cuenta", methods=["GET", "POST"])
def mi_cuenta():
    if g.usuario["rol"] == "paciente":
        return redirect(url_for("paciente_perfil"), 303)
    usuario_id = g.usuario["usuario_id"]
    doctor_id = g.usuario["dermatologo_id"]
    pref = consultar("SELECT avisos_correo, telefono FROM cuenta_preferencia WHERE usuario_id=%s",
                     (usuario_id,), uno=True) or {}
    datos = {**g.usuario, "telefono": g.usuario["telefono_profesional"] if doctor_id else pref.get("telefono"),
             "avisos_correo": pref.get("avisos_correo", False)}
    if request.method == "POST":
        datos = request.form
        telefono = request.form.get("telefono", "").strip()
        conexion = mysql.connection
        try:
            nombre, apellidos, correo = cuenta_admin_formulario()
            if (telefono or doctor_id) and not telefono_valido(telefono):
                raise ValueError("Ingresa un teléfono de 10 a 15 dígitos.")
            clave = None
            if any(request.form.get(campo) for campo in ("actual", "contrasena", "confirmacion")):
                actual = request.form.get("actual", "")
                if not 1 <= len(actual) <= 128 or not check_password_hash(g.usuario["hash_contrasena"], actual):
                    raise ValueError("La contraseña actual no es correcta.")
                clave = contrasena_nueva()
            conexion.begin()
            with conexion.cursor() as cursor:
                cursor.execute("SELECT hash_contrasena FROM usuario WHERE id=%s FOR UPDATE", (usuario_id,))
                cuenta = cursor.fetchone()
                if not cuenta or cuenta["hash_contrasena"] != g.usuario["hash_contrasena"]:
                    raise ValueError("La contraseña cambió. Vuelve a cargar el formulario.")
                guardar_cuenta(cursor, nombre, apellidos, correo, clave, g.usuario["rol"], usuario_id)
                if doctor_id:
                    cursor.execute("UPDATE dermatologo SET telefono_profesional=%s WHERE id=%s", (telefono, doctor_id))
                guardar_preferencias(cursor, usuario_id, request.form.get("avisos_correo") == "1",
                                     (telefono or None) if not doctor_id else None)
            conexion.commit()
        except (ValueError, IntegrityError) as error:
            conexion.rollback()
            if isinstance(error, IntegrityError) and error.args[0] != 1062:
                raise
            flash(str(error) if isinstance(error, ValueError) else "Ese correo ya está registrado.", "error")
        except Exception:
            conexion.rollback()
            raise
        else:
            flash("Cuenta actualizada.", "success")
            return redirect(url_for("mi_cuenta"), 303)
    return render_template("cuenta.html", datos=datos, inicio=INICIOS[g.usuario["rol"]])


@app.route("/avisos", methods=["GET", "POST"])
def mis_avisos():
    usuario_id = g.usuario["usuario_id"]
    if request.method == "POST":
        if request.form.get("accion") != "leer":
            abort(400)
        with mysql.connection.cursor() as cursor:
            cursor.execute("UPDATE aviso SET leido_en=UTC_TIMESTAMP() WHERE usuario_id=%s AND leido_en IS NULL", (usuario_id,))
        flash("Avisos marcados como leídos.", "success")
        return redirect(url_for("mis_avisos"), 303)
    avisos = consultar("""
        SELECT mensaje, fecha, leido_en FROM aviso WHERE usuario_id=%s ORDER BY id DESC
    """, (usuario_id,))
    hay_sin_leer = any(not aviso["leido_en"] for aviso in avisos)
    avisos, paginas = paginar(avisos)
    for aviso in avisos:
        aviso["local"] = aviso["fecha"].replace(tzinfo=timezone.utc).astimezone(ZONA_CLINICA)
    return render_template("avisos.html", avisos=avisos, paginas=paginas, hay_sin_leer=hay_sin_leer,
                           inicio=INICIOS[g.usuario["rol"]])


@app.cli.command("enviar-avisos")
def enviar_avisos():
    host, remitente = os.getenv("DERMACARE_SMTP_HOST"), os.getenv("DERMACARE_SMTP_FROM")
    if not host or not remitente:
        raise click.ClickException("Configura DERMACARE_SMTP_HOST y DERMACARE_SMTP_FROM.")
    conexion = mysql.connection
    if not consultar("SELECT GET_LOCK('dermacare_envio_avisos',0) AS permiso", uno=True)["permiso"]:
        return
    try:
        with conexion.cursor() as cursor:
            cursor.execute("""
                UPDATE aviso a JOIN usuario u ON u.id=a.usuario_id
                LEFT JOIN cuenta_preferencia p ON p.usuario_id=u.id
                SET a.estado_correo='omitido'
                WHERE a.estado_correo='pendiente' AND (u.estado<>'activo' OR COALESCE(p.avisos_correo,0)=0)
            """)
        pendientes = consultar("SELECT id FROM aviso WHERE estado_correo='pendiente' ORDER BY id LIMIT 100")
        if not pendientes:
            return
        with smtplib.SMTP_SSL(host, int(os.getenv("DERMACARE_SMTP_PORT", "465")), timeout=10,
                             context=ssl.create_default_context()) as smtp:
            if os.getenv("DERMACARE_SMTP_USER"):
                smtp.login(os.environ["DERMACARE_SMTP_USER"], os.environ["DERMACARE_SMTP_PASSWORD"])
            for aviso in pendientes:
                cuenta = consultar("""
                    SELECT u.correo FROM aviso a JOIN usuario u ON u.id=a.usuario_id
                    JOIN cuenta_preferencia p ON p.usuario_id=u.id
                    WHERE a.id=%s AND u.estado='activo' AND p.avisos_correo
                """, (aviso["id"],), uno=True)
                with conexion.cursor() as cursor:
                    estado = "omitido"
                    if cuenta:
                        correo = EmailMessage()
                        correo["Subject"] = "Tienes un aviso en DermaCare"
                        correo["From"] = remitente
                        correo["To"] = cuenta["correo"]
                        correo.set_content("Entra a DermaCare para consultar tus avisos. Puedes cambiar tus preferencias desde Mi cuenta.")
                        smtp.send_message(correo)
                        estado = "enviado"
                    cursor.execute("UPDATE aviso SET estado_correo=%s WHERE id=%s", (estado, aviso["id"]))
    except (OSError, smtplib.SMTPException, ValueError, KeyError) as error:
        raise click.ClickException("El envío se interrumpió. Los avisos pendientes se pueden reintentar.") from error
    finally:
        consultar("SELECT RELEASE_LOCK('dermacare_envio_avisos')", uno=True)




@app.get("/img/paciente/<nombre>.svg")
def paciente_icono(nombre):
    return send_from_directory(Path(app.root_path) / "img" / "paciente", f"{nombre}.svg")


def servicios():
    return consultar("SELECT * FROM servicio WHERE estado = 'activo' ORDER BY nombre")


def citas(historial=False, cita_id=None):
    filas = consultar("""
        SELECT c.*, s.nombre AS servicio, cl.nombre AS clinica, cl.zona_horaria, cl.direccion,
               CONCAT_WS(' ', u.nombre, u.apellidos) AS profesional
        FROM cita c JOIN servicio s ON s.id = c.servicio_id JOIN clinica cl ON cl.id = c.clinica_id
        LEFT JOIN dermatologo d ON d.id = c.dermatologo_id LEFT JOIN usuario u ON u.id = d.usuario_id
        WHERE c.paciente_id = %s AND
              (%s IS NULL OR c.id=%s) AND
              (%s IS NULL OR (c.inicio <= UTC_TIMESTAMP() OR c.estado NOT IN ('pendiente', 'confirmada')) = %s)
        ORDER BY c.inicio, c.id
    """, (g.paciente["id"], cita_id, cita_id, historial, historial))
    for cita in filas:
        cita["local"] = cita["inicio"].replace(tzinfo=timezone.utc).astimezone(ZoneInfo(cita["zona_horaria"]))
        cita["duracion"] = (cita["fin"] - cita["inicio"]) // timedelta(minutes=1)
    return filas


def estado_tratamiento(tratamiento):
    estado = tratamiento["estado"]
    if estado != "en_curso":
        return estado
    hoy = datetime.now(ZoneInfo(tratamiento["zona_horaria"])).date()
    if tratamiento["fecha_inicio"] > hoy:
        return "programado"
    if tratamiento["fecha_fin"] and tratamiento["fecha_fin"] < hoy:
        return "vencido"
    return estado


app.jinja_env.globals["estado_tratamiento"] = estado_tratamiento


def tratamientos():
    return consultar("""
        SELECT t.*, s.nombre AS servicio, cl.zona_horaria, tr.recomendaciones,
               CONCAT_WS(' ', u.nombre, u.apellidos) AS profesional
        FROM tratamiento t JOIN diagnostico d ON d.id = t.diagnostico_id
        JOIN consulta co ON co.id = d.consulta_id JOIN cita c ON c.id = co.cita_id
        JOIN servicio s ON s.id = c.servicio_id JOIN clinica cl ON cl.id = c.clinica_id
        LEFT JOIN tratamiento_recomendacion tr ON tr.tratamiento_id=t.id
        LEFT JOIN dermatologo de ON de.id = c.dermatologo_id LEFT JOIN usuario u ON u.id = de.usuario_id
        WHERE c.paciente_id = %s AND c.estado = 'completada' ORDER BY t.fecha_inicio DESC
    """, (g.paciente["id"],))


@app.get("/paciente")
def paciente_inicio():
    proximas = citas()
    indicaciones = tratamientos()
    return render_template("paciente/inicio.html", cita=proximas[0] if proximas else None,
                           tratamiento=next((t for t in indicaciones if estado_tratamiento(t) == "en_curso"), None))


@app.get("/paciente/servicios")
def paciente_servicios():
    return render_template("paciente/servicios.html", servicios=servicios())


@app.get("/paciente/citas")
def paciente_citas():
    lista, paginas = paginar(citas())
    return render_template("paciente/citas.html", citas=lista, paginas=paginas)


@app.get("/paciente/citas/<int:cita_id>")
def paciente_detalle_cita(cita_id):
    lista = citas(None, cita_id)
    if not lista:
        abort(404)
    cita = lista[0]
    futura = cita["estado"] in {"pendiente", "confirmada"} and cita["local"] > datetime.now(timezone.utc)
    return render_template("paciente/detalle_cita.html", cita=cita, futura=futura)


@app.get("/paciente/citas/historial")
def paciente_historial_citas():
    anteriores = citas(True)
    mes = request.args.get("mes", "")
    meses = sorted({c["local"].strftime("%Y-%m") for c in anteriores}, reverse=True)
    lista, paginas = paginar([c for c in reversed(anteriores) if not mes or c["local"].strftime("%Y-%m") == mes])
    return render_template("paciente/historial_citas.html", meses=meses, mes=mes, citas=lista, paginas=paginas)


@app.get("/paciente/tratamientos")
def paciente_tratamientos():
    versiones = consultar("""
        SELECT r.tratamiento_id, r.indicaciones_anteriores, r.frecuencia_anterior, r.fecha_cambio,
               p.recomendaciones_anteriores
        FROM tratamiento_revision_publicacion p JOIN tratamiento_indicacion_revision r ON r.id=p.revision_id
        JOIN tratamiento t ON t.id=r.tratamiento_id JOIN diagnostico d ON d.id=t.diagnostico_id
        JOIN consulta co ON co.id=d.consulta_id JOIN cita c ON c.id=co.cita_id
        WHERE c.paciente_id=%s AND c.estado='completada' AND p.compartida_en IS NOT NULL
        ORDER BY r.fecha_cambio DESC, r.id DESC
    """, (g.paciente["id"],))
    return render_template("paciente/tratamientos.html", tratamientos=tratamientos(), versiones=versiones)


@app.post("/paciente/citas/<int:cita_id>/cancelar")
def paciente_cancelar_cita(cita_id):
    conexion = mysql.connection
    conexion.begin()
    try:
        with conexion.cursor() as cursor:
            cursor.execute("""
                UPDATE cita SET estado = 'cancelada', motivo_cancelacion = 'Cancelada por el paciente'
                WHERE id = %s AND paciente_id = %s AND inicio > UTC_TIMESTAMP()
                  AND estado IN ('pendiente', 'confirmada')
            """, (cita_id, g.paciente["id"]))
            cancelada = cursor.rowcount == 1
            if cancelada:
                aviso_cita(cursor, cita_id, "El paciente canceló una cita.", incluir_admin=True)
        conexion.commit()
    except Exception:
        conexion.rollback()
        raise
    flash("Cita cancelada." if cancelada else "Esta cita ya no se puede cancelar.",
          "success" if cancelada else "error")
    return redirect(url_for("paciente_citas"), 303)


@app.route("/paciente/perfil", methods=["GET", "POST"])
def paciente_perfil():
    datos = g.paciente
    preferencia = consultar("SELECT avisos_correo FROM cuenta_preferencia WHERE usuario_id=%s",
                            (g.usuario["usuario_id"],), uno=True)
    avisos_correo = bool(preferencia and preferencia["avisos_correo"])
    if request.method == "POST":
        datos = request.form
        avisos_correo = request.form.get("avisos_correo") == "1"
        conexion = mysql.connection
        try:
            personales, nacimiento = datos_personales()
            clave = None
            if any(request.form.get(campo) for campo in ("actual", "contrasena", "confirmacion")):
                actual = request.form.get("actual", "")
                if not 1 <= len(actual) <= 128 or not check_password_hash(g.paciente["hash_contrasena"], actual):
                    raise ValueError("La contraseña actual no es correcta.")
                clave = contrasena_nueva()
            conexion.begin()
            with conexion.cursor() as cursor:
                cursor.execute("""
                    UPDATE usuario u JOIN paciente p ON p.usuario_id = u.id
                    SET u.nombre = %s, u.apellidos = %s, u.correo = %s, p.telefono = %s,
                        p.fecha_nacimiento = %s, u.hash_contrasena = COALESCE(%s, u.hash_contrasena)
                    WHERE p.id = %s AND u.hash_contrasena = %s
                """, (personales["nombre"], personales["apellidos"], personales["correo"], personales["telefono"], nacimiento,
                      clave, g.paciente["id"], g.paciente["hash_contrasena"]))
                if clave and not cursor.rowcount:
                    raise ValueError("La contraseña cambió. Vuelve a cargar el formulario.")
                guardar_preferencias(cursor, g.usuario["usuario_id"], avisos_correo)
            conexion.commit()
        except ValueError as error:
            conexion.rollback()
            flash(str(error), "error")
        except IntegrityError as error:
            conexion.rollback()
            if error.args[0] != 1062:
                raise
            flash("Ese correo ya está en uso.", "error")
        except Exception:
            conexion.rollback()
            raise
        else:
            flash("Cambios guardados.", "success")
            return redirect(url_for("paciente_perfil"), 303)
    return render_template("paciente/perfil.html", datos=datos, hoy=date.today(), avisos_correo=avisos_correo)


def disponibilidad(servicio, profesional_id, clinica, dia, cita_id, *, paciente_id=None, mostrar_ocupados=False):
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
            hora = local.strftime("%H:%M")
            if fin <= utc(cierre) and inicio.replace(tzinfo=timezone.utc).astimezone(zona) == local:
                if inicio > ahora and not any(c["inicio"] < fin and c["fin"] > inicio for c in ocupadas):
                    horarios[hora] = (inicio, fin)
                elif mostrar_ocupados:
                    horarios.setdefault(hora, None)
            local += timedelta(minutes=15)
    return dict(sorted(horarios.items()))


@app.route("/paciente/citas/nueva", methods=["GET", "POST"])
def paciente_solicitar_cita():
    datos = request.form if request.method == "POST" else request.args
    cita_id = datos.get("cita", type=int)
    cita = None
    if datos.get("cita"):
        disponibles = citas(False, cita_id) if cita_id else []
        cita = disponibles[0] if disponibles else None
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
                aviso_cita(cursor, cita_id or cursor.lastrowid,
                           "Se solicitó reprogramar una cita." if cita else "Se solicitó una cita.",
                           incluir_admin=True, doctor_anterior=cita["dermatologo_id"] if cita else None)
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

    horarios = disponibilidad(servicio, profesional_id, clinica, dia, cita_id,
                              mostrar_ocupados=True) if completa else {}
    hoy = datetime.now(ZoneInfo(clinica["zona_horaria"] if clinica else "America/Mexico_City")).date()
    return render_template("paciente/solicitar_cita.html", servicios=catalogo, clinicas=clinicas,
                           profesionales=profesionales, servicio=servicio, clinica=clinica, profesional=profesional,
                           fecha=fecha, horarios=horarios, completa=completa, cita=cita, motivo=motivo,
                           hoy=hoy, fecha_limite=hoy + timedelta(days=90))


# Dermatólogo
CITAS_DERMATOLOGO = """
    SELECT c.id, c.paciente_id, c.estado, c.motivo, c.inicio, c.fin, cl.zona_horaria,
           cl.nombre AS clinica, s.nombre AS servicio, CONCAT_WS(' ', u.nombre, u.apellidos) AS paciente,
           co.id AS consulta_id, u.estado AS estado_paciente
    FROM cita c JOIN paciente p ON p.id=c.paciente_id JOIN usuario u ON u.id=p.usuario_id
    JOIN clinica cl ON cl.id=c.clinica_id JOIN servicio s ON s.id=c.servicio_id
    LEFT JOIN consulta co ON co.cita_id=c.id
    WHERE c.dermatologo_id=%s
"""


def agenda_dermatologo(filtro="", *, periodo=None):
    doctor_id = g.usuario["dermatologo_id"]
    if periodo:
        citas = consultar(CITAS_DERMATOLOGO + """
            AND c.inicio >= %s AND c.inicio < %s
            ORDER BY c.inicio, c.id
        """, (doctor_id, *periodo))
    else:
        citas = consultar(CITAS_DERMATOLOGO + """
            AND (%s='' OR c.estado=%s) ORDER BY c.inicio DESC, c.id DESC
        """, (doctor_id, filtro, filtro))
    ahora = datetime.now(timezone.utc).replace(tzinfo=None)
    for cita in citas:
        cita["local"] = cita["inicio"].replace(tzinfo=timezone.utc).astimezone(ZoneInfo(cita["zona_horaria"]))
        cita["atendible"] = cita["estado"] == "confirmada" and cita["inicio"] <= ahora and not cita["consulta_id"]
        cita["confirmable"] = cita["estado"] == "pendiente" and cita["inicio"] > ahora and cita["estado_paciente"] == "activo"
    return citas


@app.get("/dermatologo")
def dermatologo_dashboard():
    hoy = datetime.now(ZONA_CLINICA).date()
    inicio, fin = intervalo_utc(hoy, hoy + timedelta(days=1))
    mes, _ = intervalo_utc(hoy.replace(day=1), hoy)
    resumen = consultar("""
        SELECT COUNT(DISTINCT c.paciente_id) AS atendidos
        FROM cita c JOIN consulta co ON co.cita_id=c.id
        WHERE c.dermatologo_id=%s AND co.fecha_atencion >= %s AND co.fecha_atencion < %s
    """, (g.usuario["dermatologo_id"], mes, fin), uno=True)
    citas = agenda_dermatologo(periodo=(inicio, fin))
    ahora = datetime.now(timezone.utc).replace(tzinfo=None)
    pendientes = sum(c["estado"] == "pendiente" for c in citas)
    confirmadas = sum(c["estado"] == "confirmada" for c in citas)
    proximas = sum(c["estado"] == "confirmada" and c["fin"] > ahora for c in citas)
    return render_template("dermatologo/dashboard.html", resumen=resumen, citas=citas, hoy=hoy,
                           pendientes=pendientes, confirmadas=confirmadas, proximas=proximas)


@app.get("/dermatologo/citas")
def dermatologo_citas():
    filtro = request.args.get("estado", "")
    citas, paginas = paginar(filtrar_citas(agenda_dermatologo(filtro), "paciente", "servicio"))
    return render_template("dermatologo/citas.html", citas=citas, filtro=filtro, paginas=paginas)


def pacientes_dermatologo(paciente_id=None):
    hoy = datetime.now(ZONA_CLINICA).date()
    doctor = g.usuario["dermatologo_id"]
    return consultar("""
        SELECT p.id, p.fecha_nacimiento, p.telefono, CONCAT_WS(' ', u.nombre, u.apellidos) AS nombre,
               CONCAT('DC-', LPAD(p.id,GREATEST(4,CHAR_LENGTH(p.id)),'0')) AS expediente,
               TIMESTAMPDIFF(YEAR,p.fecha_nacimiento,%s) AS edad,
               (SELECT MAX(co.fecha_atencion) FROM consulta co JOIN cita c ON c.id=co.cita_id
                WHERE c.paciente_id=p.id AND c.dermatologo_id=%s) AS ultima_consulta,
               (SELECT COALESCE(cd.motivo,c.motivo) FROM consulta co JOIN cita c ON c.id=co.cita_id
                LEFT JOIN consulta_detalle cd ON cd.consulta_id=co.id
                WHERE c.paciente_id=p.id AND c.dermatologo_id=%s
                ORDER BY co.fecha_atencion DESC,co.id DESC LIMIT 1) AS ultimo_motivo
        FROM paciente p JOIN usuario u ON u.id=p.usuario_id
        WHERE (%s IS NULL OR p.id=%s) AND (
            EXISTS (SELECT 1 FROM asignacion_paciente a WHERE a.paciente_id=p.id AND a.dermatologo_id=%s
                    AND a.fecha_inicio <= %s AND (a.fecha_fin IS NULL OR a.fecha_fin >= %s))
            OR EXISTS (SELECT 1 FROM cita c WHERE c.paciente_id=p.id AND c.dermatologo_id=%s
                       AND c.estado IN ('confirmada','completada'))
        )
        ORDER BY u.apellidos, u.nombre
    """, (hoy, doctor, doctor, paciente_id, paciente_id, doctor, hoy, hoy, doctor))


@app.get("/dermatologo/pacientes")
def dermatologo_pacientes():
    pacientes, paginas = paginar(filtrar_texto(pacientes_dermatologo(), "nombre", "expediente", "id"))
    for paciente in pacientes:
        ultima = paciente["ultima_consulta"]
        if ultima:
            paciente["ultima_consulta"] = ultima.replace(tzinfo=timezone.utc).astimezone(ZONA_CLINICA)
    return render_template("dermatologo/pacientes.html", pacientes=pacientes, paginas=paginas)


@app.get("/dermatologo/historial")
def dermatologo_historial():
    paciente_id = request.args.get("paciente", type=int)
    if not paciente_id:
        return redirect(url_for("dermatologo_pacientes"))
    pacientes = pacientes_dermatologo(paciente_id)
    if not pacientes:
        abort(404)
    consultas = consultar("""
        SELECT co.id, co.fecha_atencion, co.antecedentes, co.hallazgos, co.notas_clinicas, s.nombre AS servicio,
               detalle.motivo, detalle.sintomas, detalle.exploracion, d.descripcion AS diagnostico
        FROM consulta co JOIN cita c ON c.id=co.cita_id JOIN servicio s ON s.id=c.servicio_id
        LEFT JOIN consulta_detalle detalle ON detalle.consulta_id=co.id
        LEFT JOIN diagnostico d ON d.consulta_id=co.id AND d.es_principal=TRUE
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
    motivo, sintomas, exploracion, diagnostico, antecedentes, notas = (
        request.form.get(campo, "").strip()
        for campo in ("motivo", "sintomas", "exploracion", "diagnostico", "antecedentes", "notas")
    )
    if (not cita_id or not all((motivo, sintomas, exploracion, diagnostico)) or len(motivo) > 500
            or any(len(texto) > 4000 for texto in (sintomas, exploracion, diagnostico, antecedentes, notas))):
        flash("Completa la cita, el motivo, los síntomas, la exploración y el diagnóstico.", "error")
        citas = [c for c in agenda_dermatologo("confirmada") if c["atendible"]]
        return render_template("dermatologo/consulta.html", citas=citas, cita_id=cita_id), 422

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
            """, (cita_id, antecedentes or None, exploracion, notas or None))
            consulta_id = cursor.lastrowid
            cursor.execute("""
                INSERT INTO consulta_detalle (consulta_id,motivo,sintomas,exploracion) VALUES (%s,%s,%s,%s)
            """, (consulta_id, motivo, sintomas, exploracion))
            cursor.execute("""
                INSERT INTO diagnostico (consulta_id,descripcion,es_principal) VALUES (%s,%s,TRUE)
            """, (consulta_id, diagnostico))
            aviso_cita(cursor, cita_id, "Se registró la atención de una cita.")
        conexion.commit()
    except (ValueError, IntegrityError) as error:
        conexion.rollback()
        flash(str(error) if isinstance(error, ValueError) else "La cita ya tiene una consulta registrada.", "error")
        return redirect(url_for("dermatologo_consulta", cita=cita_id), 303)
    except Exception:
        conexion.rollback()
        raise
    flash("Consulta y diagnóstico guardados. Puedes indicar el tratamiento.", "success")
    return redirect(url_for("dermatologo_diagnosticos", consulta=consulta_id), 303)


def guardar_correccion_indicaciones(cursor, consulta_id, accion):
    tratamiento_id = request.form.get("tratamiento_id", type=int)
    conexion = mysql.connection
    conexion.begin()
    try:
        cursor.execute("""
            SELECT t.indicaciones, t.frecuencia, tr.recomendaciones
            FROM tratamiento t JOIN diagnostico d ON d.id=t.diagnostico_id
            LEFT JOIN tratamiento_recomendacion tr ON tr.tratamiento_id=t.id
            WHERE t.id=%s AND d.consulta_id=%s FOR UPDATE
        """, (tratamiento_id, consulta_id))
        actual = cursor.fetchone()
        if not actual:
            abort(404)

        if accion == "restaurar_indicaciones":
            cursor.execute("""
                SELECT r.indicaciones_anteriores, r.frecuencia_anterior, p.recomendaciones_anteriores
                FROM tratamiento_indicacion_revision r LEFT JOIN tratamiento_revision_publicacion p ON p.revision_id=r.id
                WHERE r.id=%s AND r.tratamiento_id=%s
            """, (request.form.get("revision_id", type=int), tratamiento_id))
            anterior = cursor.fetchone()
            if not anterior:
                abort(404)
            indicaciones, frecuencia = anterior["indicaciones_anteriores"], anterior["frecuencia_anterior"]
            recomendaciones = anterior["recomendaciones_anteriores"]
        else:
            indicaciones = request.form.get("indicaciones", "").strip()
            frecuencia = request.form.get("frecuencia", "").strip() or None
            recomendaciones = request.form.get("recomendaciones", "").strip() or None
            if (not 1 <= len(indicaciones) <= 4000 or (frecuencia and len(frecuencia) > 150)
                    or (recomendaciones and len(recomendaciones) > 4000)):
                raise ValueError("Escribe las indicaciones y revisa la longitud de la frecuencia.")

        if (indicaciones, frecuencia, recomendaciones) == (actual["indicaciones"], actual["frecuencia"], actual["recomendaciones"]):
            conexion.commit()
            return False
        cursor.execute("""
            INSERT INTO tratamiento_indicacion_revision
                (tratamiento_id, usuario_id, indicaciones_anteriores, frecuencia_anterior, fecha_cambio)
            VALUES (%s,%s,%s,%s,UTC_TIMESTAMP(6))
        """, (tratamiento_id, g.usuario["usuario_id"], actual["indicaciones"], actual["frecuencia"]))
        cursor.execute("""
            INSERT INTO tratamiento_revision_publicacion (revision_id,recomendaciones_anteriores) VALUES (%s,%s)
        """, (cursor.lastrowid, actual["recomendaciones"]))
        cursor.execute("UPDATE tratamiento SET indicaciones=%s, frecuencia=%s WHERE id=%s",
                       (indicaciones, frecuencia, tratamiento_id))
        guardar_recomendaciones(cursor, tratamiento_id, recomendaciones)
        conexion.commit()
        return True
    except Exception:
        conexion.rollback()
        raise


def guardar_recomendaciones(cursor, tratamiento_id, recomendaciones):
    if recomendaciones:
        cursor.execute("""
            INSERT INTO tratamiento_recomendacion (tratamiento_id,recomendaciones) VALUES (%s,%s)
            ON DUPLICATE KEY UPDATE recomendaciones=VALUES(recomendaciones)
        """, (tratamiento_id, recomendaciones))
    else:
        cursor.execute("DELETE FROM tratamiento_recomendacion WHERE tratamiento_id=%s", (tratamiento_id,))


@app.route("/dermatologo/diagnosticos", methods=["GET", "POST"])
def dermatologo_diagnosticos():
    doctor_id = g.usuario["dermatologo_id"]
    consulta_id = (request.form if request.method == "POST" else request.args).get("consulta", type=int)
    consultas = consultar("""
        SELECT co.id, co.fecha_atencion, c.id AS cita_id, c.paciente_id, CONCAT_WS(' ',u.nombre,u.apellidos) AS paciente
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
        mensaje, nivel = "Datos guardados.", "success"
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
                    if inicio.year < 1000 or (fin is not None and fin < inicio):
                        raise ValueError("La fecha de inicio debe ser válida y la fecha de fin no puede ser anterior.")
                    recomendaciones = request.form.get("recomendaciones", "").strip()
                    if not (1 <= len(nombre) <= 150 and 1 <= len(indicaciones) <= 4000
                            and 1 <= len(frecuencia) <= 150 and len(recomendaciones) <= 4000):
                        raise ValueError("Revisa el nombre, las indicaciones y la frecuencia del tratamiento.")
                    conexion = mysql.connection
                    conexion.begin()
                    try:
                        cursor.execute("""
                            INSERT INTO tratamiento (diagnostico_id,nombre,indicaciones,frecuencia,fecha_inicio,fecha_fin)
                            VALUES (%s,%s,%s,%s,%s,%s)
                        """, (diagnostico_id, nombre, indicaciones, frecuencia, inicio, fin))
                        guardar_recomendaciones(cursor, cursor.lastrowid, recomendaciones)
                        aviso_cita(cursor, consulta["cita_id"], "Tienes indicaciones nuevas en tu portal.")
                        conexion.commit()
                    except Exception:
                        conexion.rollback()
                        raise
                elif accion in {"editar_indicaciones", "restaurar_indicaciones"}:
                    if guardar_correccion_indicaciones(cursor, consulta_id, accion):
                        mensaje = ("Versión anterior restaurada." if accion == "restaurar_indicaciones"
                                   else "Indicaciones actualizadas.")
                    else:
                        mensaje, nivel = "Las indicaciones ya tenían ese contenido.", "info"
                elif accion in {"compartir_version", "retirar_version"}:
                    revision_id = request.form.get("revision_id", type=int)
                    cursor.execute("""
                        SELECT r.id FROM tratamiento_indicacion_revision r
                        JOIN tratamiento t ON t.id=r.tratamiento_id JOIN diagnostico d ON d.id=t.diagnostico_id
                        WHERE r.id=%s AND d.consulta_id=%s
                    """, (revision_id, consulta_id))
                    if not cursor.fetchone():
                        abort(404)
                    cursor.execute("""
                        INSERT INTO tratamiento_revision_publicacion (revision_id,compartida_en)
                        VALUES (%s,IF(%s,UTC_TIMESTAMP(),NULL))
                        ON DUPLICATE KEY UPDATE compartida_en=VALUES(compartida_en)
                    """, (revision_id, accion == "compartir_version"))
                    mensaje = "Versión compartida con el paciente." if accion == "compartir_version" else "Versión retirada del portal del paciente."
                else:
                    abort(400)
        except ValueError as error:
            flash(str(error), "error")
        except IntegrityError as error:
            if error.args[0] != 1062 or accion != "diagnostico":
                raise
            flash("Esta consulta ya tiene un diagnóstico principal.", "error")
        else:
            flash(mensaje, nivel)
        return redirect(url_for("dermatologo_diagnosticos", consulta=consulta_id), 303)
    tratamientos = consultar("""
        SELECT t.id, t.diagnostico_id, t.nombre, t.indicaciones, t.frecuencia, t.estado,
               t.fecha_inicio, t.fecha_fin, cl.zona_horaria, tr.recomendaciones
        FROM tratamiento t JOIN diagnostico d ON d.id=t.diagnostico_id
        JOIN consulta co ON co.id=d.consulta_id JOIN cita c ON c.id=co.cita_id
        JOIN clinica cl ON cl.id=c.clinica_id
        LEFT JOIN tratamiento_recomendacion tr ON tr.tratamiento_id=t.id
        WHERE d.consulta_id=%s ORDER BY t.id DESC
    """, (consulta_id,)) if consulta else []
    revisiones = consultar("""
        SELECT r.id, r.tratamiento_id, r.indicaciones_anteriores, r.frecuencia_anterior, r.fecha_cambio,
               p.recomendaciones_anteriores, p.compartida_en,
               CONCAT_WS(' ', u.nombre, u.apellidos) AS autor
        FROM tratamiento_indicacion_revision r JOIN usuario u ON u.id=r.usuario_id
        LEFT JOIN tratamiento_revision_publicacion p ON p.revision_id=r.id
        JOIN tratamiento t ON t.id=r.tratamiento_id JOIN diagnostico d ON d.id=t.diagnostico_id
        WHERE d.consulta_id=%s ORDER BY r.fecha_cambio DESC, r.id DESC
    """, (consulta_id,)) if tratamientos else []
    anteriores = consultar("""
        SELECT t.nombre, t.fecha_inicio, d.consulta_id
        FROM tratamiento t JOIN diagnostico d ON d.id=t.diagnostico_id
        JOIN consulta co ON co.id=d.consulta_id JOIN cita c ON c.id=co.cita_id
        WHERE c.paciente_id=%s AND c.dermatologo_id=%s AND d.consulta_id<>%s
        ORDER BY t.fecha_inicio DESC, t.id DESC
    """, (consulta["paciente_id"], doctor_id, consulta_id)) if consulta else []
    return render_template("dermatologo/diagnosticos.html", consultas=consultas, consulta=consulta,
                           diagnosticos=diagnosticos, tratamientos=tratamientos, revisiones=revisiones, anteriores=anteriores,
                           hoy=date.today())


def foto_autorizada():
    archivo = request.files.get("foto")
    if not archivo or not archivo.filename:
        return None
    if request.form.get("consentimiento") != "1":
        raise ValueError("Confirma que el paciente autorizó la fotografía.")
    contenido = archivo.stream.read(LIMITE_FOTO + 1)
    if len(contenido) > LIMITE_FOTO:
        raise ValueError("La fotografía no puede exceder 5 MB.")
    try:
        with Image.open(BytesIO(contenido), formats=("JPEG", "PNG")) as imagen:
            if imagen.width * imagen.height > 16_000_000 or getattr(imagen, "n_frames", 1) != 1:
                raise ValueError("Usa una foto estática de hasta 16 megapíxeles.")
            formato = imagen.format
            salida = BytesIO()
            limpia = ImageOps.exif_transpose(imagen)
            if formato == "JPEG" and limpia.mode not in {"L", "RGB"}:
                limpia = limpia.convert("RGB")
            transparencia = limpia.info.get("transparency")
            limpia.info.clear()
            if formato == "PNG" and transparencia is not None and limpia.mode in {"P", "L", "RGB"}:
                limpia.info["transparency"] = transparencia
            limpia.save(salida, format=formato, optimize=formato == "PNG")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        raise ValueError("La fotografía debe ser un JPG o PNG válido.") from error
    if salida.tell() > LIMITE_FOTO:
        raise ValueError("La fotografía procesada excede 5 MB.")
    return ("image/jpeg" if formato == "JPEG" else "image/png", salida.getvalue())


def guardar_foto(cursor, seguimiento_id, foto):
    cursor.execute("""
        INSERT INTO seguimiento_foto (seguimiento_id,tipo,imagen,autorizado_en)
        VALUES (%s,%s,%s,UTC_TIMESTAMP())
    """, (seguimiento_id, *foto))


@app.get("/dermatologo/fotografias/<int:foto_id>")
def dermatologo_foto(foto_id):
    foto = consultar("""
        SELECT f.tipo,f.imagen FROM seguimiento_foto f JOIN seguimiento s ON s.id=f.seguimiento_id
        JOIN tratamiento t ON t.id=s.tratamiento_id JOIN diagnostico d ON d.id=t.diagnostico_id
        JOIN consulta co ON co.id=d.consulta_id JOIN cita c ON c.id=co.cita_id
        WHERE f.id=%s AND s.dermatologo_id=%s AND c.dermatologo_id=%s
    """, (foto_id, g.usuario["dermatologo_id"], g.usuario["dermatologo_id"]), uno=True)
    if not foto:
        abort(404)
    respuesta = send_file(BytesIO(foto["imagen"]), mimetype=foto["tipo"], conditional=False, etag=False)
    respuesta.headers["X-Content-Type-Options"] = "nosniff"
    return respuesta


@app.route("/dermatologo/seguimiento", methods=["GET", "POST"])
def dermatologo_seguimiento():
    doctor_id = g.usuario["dermatologo_id"]
    tratamiento_id = (request.form if request.method == "POST" else request.args).get("tratamiento", type=int)
    tratamientos = consultar("""
        SELECT t.id, t.nombre, t.estado, t.fecha_inicio, t.fecha_fin, cl.zona_horaria,
               dg.descripcion AS diagnostico,c.paciente_id,
               CONCAT_WS(' ',u.nombre,u.apellidos) AS paciente
        FROM tratamiento t JOIN diagnostico dg ON dg.id=t.diagnostico_id JOIN consulta co ON co.id=dg.consulta_id
        JOIN cita c ON c.id=co.cita_id JOIN paciente p ON p.id=c.paciente_id JOIN usuario u ON u.id=p.usuario_id
        JOIN clinica cl ON cl.id=c.clinica_id
        WHERE c.dermatologo_id=%s ORDER BY t.id DESC
    """, (doctor_id,))
    tratamiento = next((t for t in tratamientos if t["id"] == tratamiento_id), None)
    if tratamiento_id and not tratamiento:
        abort(404)
    hoy = datetime.now(ZoneInfo(tratamiento["zona_horaria"]) if tratamiento else ZONA_CLINICA).date()
    if request.method == "POST":
        if not tratamiento:
            abort(400)
        if request.form.get("accion") == "adjuntar":
            seguimiento_id = request.form.get("seguimiento", type=int)
            if not consultar("""
                SELECT id FROM seguimiento WHERE id=%s AND tratamiento_id=%s AND dermatologo_id=%s
            """, (seguimiento_id, tratamiento_id, doctor_id), uno=True):
                abort(404)
            try:
                foto = foto_autorizada()
                if not foto:
                    raise ValueError("Selecciona una fotografía para adjuntar.")
                with mysql.connection.cursor() as cursor:
                    guardar_foto(cursor, seguimiento_id, foto)
            except ValueError as error:
                flash(str(error), "error")
            else:
                flash("Fotografía clínica adjuntada.", "success")
            return redirect(url_for("dermatologo_seguimiento", tratamiento=tratamiento_id), 303)
        evolucion, observaciones = (request.form.get(campo, "").strip() for campo in ("evolucion", "observaciones"))
        revision = request.form.get("revision", "")
        estado = request.form.get("estado", "")
        try:
            proxima = date.fromisoformat(revision) if revision else None
            if not (1 <= len(evolucion) <= 4000 and len(observaciones) <= 4000
                    and (proxima is None or proxima >= hoy) and tratamiento["fecha_inicio"] <= hoy
                    and estado in {"en_curso", "finalizado", "suspendido"}):
                raise ValueError("Revisa la evolución, el estado y la fecha de la próxima revisión.")
            foto = foto_autorizada()
        except ValueError as error:
            flash(str(error) if not str(error).startswith("Invalid isoformat") else "Ingresa una fecha de revisión válida.", "error")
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
                    if foto:
                        guardar_foto(cursor, cursor.lastrowid, foto)
                conexion.commit()
            except Exception:
                conexion.rollback()
                raise
            flash("Seguimiento registrado.", "success")
        return redirect(url_for("dermatologo_seguimiento", tratamiento=tratamiento_id), 303)
    seguimientos = consultar("""
        SELECT id, fecha, evolucion, observaciones, proxima_revision FROM seguimiento
        WHERE tratamiento_id=%s AND dermatologo_id=%s ORDER BY fecha DESC, id DESC
    """, (tratamiento_id, doctor_id)) if tratamiento else []
    fotos = consultar("""
        SELECT f.id, f.seguimiento_id FROM seguimiento_foto f JOIN seguimiento s ON s.id=f.seguimiento_id
        WHERE s.tratamiento_id=%s AND s.dermatologo_id=%s ORDER BY f.id
    """, (tratamiento_id, doctor_id)) if seguimientos else []
    return render_template("dermatologo/seguimiento.html", tratamientos=tratamientos, tratamiento=tratamiento,
                           seguimientos=seguimientos, fotos=fotos, hoy=hoy, limite_foto=LIMITE_FOTO)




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
    hoy = datetime.now(ZONA_CLINICA).date()
    inicio, fin = intervalo_utc(hoy, hoy + timedelta(days=1))
    mes, _ = intervalo_utc(hoy.replace(day=1), hoy)
    resumen = consultar("""
        SELECT (SELECT COUNT(*) FROM paciente p JOIN usuario u ON u.id = p.usuario_id WHERE u.estado = 'activo') AS pacientes,
               (SELECT COUNT(*) FROM dermatologo d JOIN usuario u ON u.id = d.usuario_id WHERE u.estado = 'activo') AS dermatologos,
               (SELECT COUNT(*) FROM cita WHERE estado = 'pendiente') AS pendientes,
               (SELECT COUNT(*) FROM servicio WHERE estado = 'activo') AS servicios,
               (SELECT COUNT(*) FROM cita WHERE inicio >= %s AND inicio < %s
                  AND estado IN ('pendiente','confirmada','completada')) AS hoy,
               (SELECT COUNT(*) FROM usuario WHERE rol='paciente' AND fecha_registro >= %s
                  AND fecha_registro < %s) AS altas
    """, (inicio, fin, mes, fin), uno=True)
    proximas = consultar("""
        SELECT c.id, c.inicio, c.estado, cl.zona_horaria, s.nombre AS servicio,
               CONCAT_WS(' ',u.nombre,u.apellidos) AS paciente,
               CONCAT_WS(' ',du.nombre,du.apellidos) AS profesional
        FROM cita c JOIN paciente p ON p.id = c.paciente_id JOIN usuario u ON u.id = p.usuario_id
        JOIN clinica cl ON cl.id = c.clinica_id JOIN servicio s ON s.id = c.servicio_id
        LEFT JOIN dermatologo d ON d.id=c.dermatologo_id LEFT JOIN usuario du ON du.id=d.usuario_id
        WHERE c.inicio >= %s AND c.inicio < %s AND c.estado IN ('pendiente', 'confirmada', 'completada')
        ORDER BY c.inicio LIMIT 8
    """, (inicio, fin))
    for cita in proximas:
        cita["local"] = cita["inicio"].replace(tzinfo=timezone.utc).astimezone(ZoneInfo(cita["zona_horaria"]))
    return render_template("administrador/dashboard.html", resumen=resumen, proximas=proximas, hoy=hoy)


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
    rol, estado = request.args.get("rol", ""), request.args.get("estado", "")
    usuarios, paginas = paginar([u for u in filtrar_texto(usuarios, "nombre", "apellidos", "correo")
                                 if (not rol or u["rol"] == rol) and (not estado or u["estado"] == estado)])
    return render_template("administrador/usuarios.html", usuarios=usuarios, usuario_editado=usuario, paginas=paginas,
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
                if estado == "inactivo" and usuario["rol"] == "dermatologo":
                    cursor.execute("SELECT id FROM dermatologo WHERE usuario_id=%s FOR UPDATE", (usuario_id,))
                    perfil = cursor.fetchone()
                    if perfil:
                        cursor.execute("""
                            SELECT id FROM cita WHERE dermatologo_id=%s AND estado='confirmada'
                              AND fin > UTC_TIMESTAMP() LIMIT 1 FOR UPDATE
                        """, (perfil["id"],))
                        if cursor.fetchone():
                            raise ValueError(
                                "Reasigna o cancela las citas confirmadas pendientes de atención antes de desactivar al dermatólogo."
                            )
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
        flash("La cuenta tiene citas, asignaciones o registros clínicos. Puedes desactivarla para conservar sus datos."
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
    hoy = datetime.now(ZONA_CLINICA).date()
    pacientes = consultar("""
        SELECT p.id, p.tipo_documento, p.numero_documento, p.telefono, p.fecha_nacimiento,
               u.id AS usuario_id, u.nombre, u.apellidos, u.correo, u.estado, u.fecha_registro,
               EXISTS(SELECT 1 FROM cita c JOIN consulta co ON co.cita_id = c.id
                      JOIN diagnostico dg ON dg.consulta_id = co.id JOIN tratamiento t ON t.diagnostico_id = dg.id
                      WHERE c.paciente_id = p.id AND t.estado = 'en_curso' AND t.fecha_inicio <= %s
                        AND (t.fecha_fin IS NULL OR t.fecha_fin >= %s)) AS en_tratamiento
        FROM paciente p JOIN usuario u ON u.id = p.usuario_id ORDER BY u.apellidos, u.nombre, p.id
    """, (hoy, hoy))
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
    dermatologos = consultar("""
        SELECT d.id, CONCAT_WS(' ',u.nombre,u.apellidos) AS nombre
        FROM dermatologo d JOIN usuario u ON u.id=d.usuario_id WHERE u.estado='activo' ORDER BY nombre
    """) if paciente else []
    asignaciones = consultar("""
        SELECT CONCAT_WS(' ',u.nombre,u.apellidos) AS nombre, a.fecha_inicio, a.fecha_fin, u.estado
        FROM asignacion_paciente a JOIN dermatologo d ON d.id=a.dermatologo_id
        JOIN usuario u ON u.id=d.usuario_id
        WHERE a.paciente_id=%s AND a.fecha_inicio <= %s AND (a.fecha_fin IS NULL OR a.fecha_fin >= %s)
        ORDER BY nombre
    """, (paciente_id, hoy, hoy)) if paciente else []
    estado = request.args.get("estado", "")
    pacientes, paginas = paginar([p for p in filtrar_texto(pacientes, "nombre", "apellidos", "numero_documento", "correo", "telefono")
                                  if not estado or p["estado"] == estado])
    return render_template("administrador/pacientes.html", pacientes=pacientes, paciente_editado=paciente,
                           dermatologos=dermatologos, asignaciones=asignaciones, paginas=paginas,
                           formulario=formulario, hoy=hoy,
                           mostrar_formulario=bool(paciente or request.method == "POST" or request.args.get("nuevo")))




@app.post("/administrador/pacientes/<int:paciente_id>/asignar")
def administrador_asignar_paciente(paciente_id):
    doctor = request.form.get("dermatologo_id", type=int)
    hoy = datetime.now(ZONA_CLINICA).date()
    fin = request.form.get("fecha_fin", "")
    conexion = mysql.connection
    conexion.begin()
    try:
        with conexion.cursor() as cursor:
            cursor.execute("""
                SELECT u.estado FROM paciente p JOIN usuario u ON u.id=p.usuario_id WHERE p.id=%s FOR UPDATE
            """, (paciente_id,))
            paciente = cursor.fetchone()
            if not paciente:
                abort(404)
            if paciente["estado"] != "activo":
                raise ValueError("Reactiva la cuenta del paciente antes de asignarle un dermatólogo.")
            try:
                fecha_fin = date.fromisoformat(fin) if fin else None
            except ValueError as error:
                raise ValueError("Elige una fecha de fin válida.") from error
            if fecha_fin and fecha_fin < hoy:
                raise ValueError("La fecha de fin debe ser hoy o posterior.")
            cursor.execute("""
                SELECT d.id FROM dermatologo d JOIN usuario u ON u.id=d.usuario_id
                WHERE d.id=%s AND u.estado='activo' FOR UPDATE
            """, (doctor,))
            if not cursor.fetchone():
                raise ValueError("Selecciona un dermatólogo activo.")
            cursor.execute("""
                SELECT 1 FROM asignacion_paciente WHERE paciente_id=%s AND dermatologo_id=%s
                    AND (fecha_fin IS NULL OR fecha_fin >= %s) AND (%s IS NULL OR fecha_inicio <= %s)
            """, (paciente_id, doctor, hoy, fecha_fin, fecha_fin))
            if cursor.fetchone():
                raise ValueError("El paciente ya tiene una asignación con este dermatólogo en ese periodo.")
            cursor.execute("""
                INSERT INTO asignacion_paciente (paciente_id,dermatologo_id,fecha_inicio,fecha_fin)
                VALUES (%s,%s,%s,%s)
            """, (paciente_id, doctor, hoy, fecha_fin))
        conexion.commit()
    except ValueError as error:
        conexion.rollback()
        flash(str(error), "error")
    except Exception:
        conexion.rollback()
        raise
    else:
        flash("Dermatólogo asignado al paciente.", "success")
    return redirect(url_for("administrador_pacientes", id=paciente_id, _anchor="asignaciones"), 303)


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
        SELECT d.id, d.especialidad, d.cedula_profesional, u.nombre, u.apellidos, u.correo, u.estado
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
    estado = request.args.get("estado", "")
    lista, paginas = paginar([d for d in filtrar_texto(lista, "nombre", "apellidos", "correo", "especialidad", "cedula_profesional")
                              if not estado or d["estado"] == estado])
    if lista:
        marcadores = ",".join(["%s"] * len(lista))
        por_dermatologo = {persona["id"]: [] for persona in lista}
        horarios_lista = consultar(f"""
            SELECT dermatologo_id,dia_semana,LEFT(hora_inicio,5) AS inicio,LEFT(hora_fin,5) AS fin
            FROM disponibilidad_dermatologo WHERE dermatologo_id IN ({marcadores})
            ORDER BY dia_semana,hora_inicio
        """, tuple(por_dermatologo))
        for horario in horarios_lista:
            por_dermatologo[horario["dermatologo_id"]].append(horario)
        for persona in lista:
            persona["horarios"] = por_dermatologo[persona["id"]]
    return render_template("administrador/dermatologos.html", dermatologos=lista, dermatologo=dermatologo, formulario=formulario,
                           paginas=paginas,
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
    lista, paginas = paginar(filtrar_texto(catalogo, "nombre", "descripcion"))
    return render_template("administrador/servicios.html", servicios=lista, servicio=seleccionado,
                           formulario=formulario, paginas=paginas)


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
    equipo = consultar("""
        SELECT d.id,CONCAT_WS(' ',u.nombre,u.apellidos) AS nombre,u.estado,
               h.dia_semana,LEFT(h.hora_inicio,5) AS inicio,LEFT(h.hora_fin,5) AS fin
        FROM dermatologo d JOIN usuario u ON u.id=d.usuario_id
        LEFT JOIN disponibilidad_dermatologo h ON h.dermatologo_id=d.id
        ORDER BY nombre,d.id,h.dia_semana,h.hora_inicio
    """)
    return render_template("administrador/configuracion.html", clinicas=clinicas, clinica=clinica,
                           horarios=horarios, formulario=formulario, equipo=equipo)


def gestionar_cita(cita_id, accion, *, profesional_id=None, motivo="", fecha=None, horario=None, propietario=None):
    cita = consultar("""
        SELECT c.paciente_id,c.dermatologo_id,p.usuario_id
        FROM cita c JOIN paciente p ON p.id=c.paciente_id WHERE c.id=%s
    """, (cita_id,), uno=True)
    if not cita or (propietario and cita["dermatologo_id"] != propietario):
        abort(404)

    asignar = accion in {"confirmada", "reasignar", "reprogramar"}
    conexion = mysql.connection
    conexion.begin()
    try:
        if asignar:
            cuenta = consultar("SELECT estado FROM usuario WHERE id=%s FOR UPDATE", (cita["usuario_id"],), uno=True)
            if not cuenta or cuenta["estado"] != "activo":
                raise ValueError("La cuenta del paciente está inactiva. Reactívala antes de modificar la reserva.")
        consultar("SELECT id FROM paciente WHERE id=%s FOR UPDATE", (cita["paciente_id"],), uno=True)
        if asignar:
            profesional_id = profesional_id or cita["dermatologo_id"]
            consultar("SELECT id FROM dermatologo WHERE id=%s FOR UPDATE", (profesional_id,), uno=True)
        cita = consultar("SELECT * FROM cita WHERE id=%s FOR UPDATE", (cita_id,), uno=True)
        if not cita or (propietario and cita["dermatologo_id"] != propietario):
            abort(404)
        ahora = datetime.now(timezone.utc).replace(tzinfo=None)
        if cita["estado"] not in {"pendiente", "confirmada"}:
            raise ValueError("La cita ya tiene un estado final.")

        inicio, fin = cita["inicio"], cita["fin"]
        estado = accion
        if asignar:
            if accion == "confirmada" and (cita["estado"] != "pendiente" or inicio <= ahora):
                raise ValueError("Solo se pueden confirmar citas pendientes y futuras.")
            if accion == "reasignar":
                if cita["estado"] != "confirmada" or inicio <= ahora:
                    raise ValueError("Solo se pueden reasignar citas confirmadas que aún no comienzan.")
                if profesional_id == cita["dermatologo_id"]:
                    raise ValueError("Selecciona un dermatólogo distinto.")
            if accion == "reprogramar" and (inicio <= ahora or not fecha or not horario):
                raise ValueError("Elige una fecha y un horario disponibles para una cita futura.")
            habilitado = consultar("""
                SELECT 1 FROM dermatologo_servicio ds JOIN dermatologo d ON d.id=ds.dermatologo_id
                JOIN usuario u ON u.id=d.usuario_id JOIN servicio s ON s.id=ds.servicio_id
                WHERE d.id=%s AND s.id=%s AND u.estado='activo' AND (%s OR s.estado='activo')
            """, (profesional_id, cita["servicio_id"], accion != "confirmada"), uno=True)
            if not habilitado:
                raise ValueError("Selecciona un dermatólogo activo que ofrezca el servicio.")
            clinica = consultar("SELECT id,zona_horaria FROM clinica WHERE id=%s", (cita["clinica_id"],), uno=True)
            local = inicio.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(clinica["zona_horaria"]))
            duracion = (fin - inicio) // timedelta(minutes=1)
            horarios = disponibilidad({"duracion_minutos":duracion}, profesional_id, clinica, fecha or local.date(),
                                      cita_id, paciente_id=cita["paciente_id"])
            if accion == "reprogramar":
                disponible = horarios.get(horario)
                if not disponible:
                    raise ValueError("El profesional ya no está disponible para ese horario.")
                inicio, fin = disponible
                estado = cita["estado"]
            else:
                if (inicio, fin) not in horarios.values():
                    raise ValueError("El profesional ya no está disponible para ese horario.")
                estado = "confirmada"
        elif estado == "cancelada":
            if not 1 <= len(motivo) <= 500:
                raise ValueError("Escribe el motivo de cancelación.")
        else:
            if cita["estado"] != "confirmada" or inicio > ahora:
                raise ValueError("La cita debe haber comenzado y estar confirmada.")
            consulta = consultar("SELECT id FROM consulta WHERE cita_id=%s", (cita_id,), uno=True)
            if estado == "completada" and not consulta:
                raise ValueError("La consulta debe estar registrada para completar la cita.")
            if estado == "no_asistio" and (consulta or fin > ahora):
                raise ValueError("La cita debe haber terminado sin una consulta registrada.")

        with conexion.cursor() as cursor:
            asignado = profesional_id if asignar else cita["dermatologo_id"]
            cursor.execute("""
                UPDATE cita SET estado=%s,dermatologo_id=%s,inicio=%s,fin=%s,motivo_cancelacion=%s WHERE id=%s
            """, (estado, asignado, inicio, fin, motivo if estado == "cancelada" else None, cita_id))
            if cursor.rowcount:
                mensajes = {"confirmada":"Se confirmó una cita.", "reasignar":"Cambió el profesional de una cita.",
                            "reprogramar":"Cambió la fecha u hora de una cita.", "cancelada":"Se canceló una cita.",
                            "no_asistio":"Se registró una inasistencia.", "completada":"Se completó una cita."}
                aviso_cita(cursor, cita_id, mensajes[accion], incluir_admin=bool(propietario),
                           doctor_anterior=cita["dermatologo_id"] if asignado != cita["dermatologo_id"] else None)
        conexion.commit()
    except Exception:
        conexion.rollback()
        raise


@app.post("/dermatologo/citas/<int:cita_id>/confirmar")
def dermatologo_confirmar_cita(cita_id):
    doctor = g.usuario["dermatologo_id"]
    try:
        gestionar_cita(cita_id, "confirmada", profesional_id=doctor, propietario=doctor)
    except ValueError as error:
        flash(str(error), "error")
    else:
        flash("Cita confirmada.", "success")
    return redirect(url_for("dermatologo_citas"), 303)


@app.route("/administrador/citas/<int:cita_id>/reprogramar", methods=["GET", "POST"])
def administrador_reprogramar_cita(cita_id):
    cita = consultar("""
        SELECT c.*,cl.zona_horaria,cl.nombre AS clinica,s.nombre AS servicio,
               CONCAT_WS(' ',u.nombre,u.apellidos) AS paciente
        FROM cita c JOIN clinica cl ON cl.id=c.clinica_id JOIN servicio s ON s.id=c.servicio_id
        JOIN paciente p ON p.id=c.paciente_id JOIN usuario u ON u.id=p.usuario_id WHERE c.id=%s
    """, (cita_id,), uno=True)
    if not cita:
        abort(404)
    if cita["estado"] not in {"pendiente","confirmada"} or cita["inicio"] <= datetime.now(timezone.utc).replace(tzinfo=None):
        flash("Solo se pueden reprogramar citas futuras pendientes o confirmadas.", "error")
        return redirect(url_for("administrador_citas"), 303)
    datos = request.form if request.method == "POST" else request.args
    profesional_id = datos.get("dermatologo_id", cita["dermatologo_id"], type=int)
    zona = ZoneInfo(cita["zona_horaria"])
    hoy = datetime.now(zona).date()
    fecha = datos.get("fecha", cita["inicio"].replace(tzinfo=timezone.utc).astimezone(zona).date().isoformat())
    try:
        dia = date.fromisoformat(fecha)
    except ValueError:
        dia = None
    profesionales = consultar("""
        SELECT d.id,CONCAT_WS(' ',u.nombre,u.apellidos) AS nombre
        FROM dermatologo_servicio ds JOIN dermatologo d ON d.id=ds.dermatologo_id
        JOIN usuario u ON u.id=d.usuario_id WHERE ds.servicio_id=%s AND u.estado='activo' ORDER BY nombre
    """, (cita["servicio_id"],))
    profesional = next((p for p in profesionales if p["id"] == profesional_id), None)
    if request.method == "POST":
        try:
            if not profesional:
                raise ValueError("Selecciona un dermatólogo activo que ofrezca el servicio.")
            gestionar_cita(cita_id, "reprogramar", profesional_id=profesional_id, fecha=dia, horario=datos.get("horario"))
        except ValueError as error:
            flash(str(error), "error")
        else:
            flash("Cita reprogramada.", "success")
            return redirect(url_for("administrador_citas", cita=cita_id, _anchor=f"cita-{cita_id}"), 303)
    duracion = (cita["fin"] - cita["inicio"]) // timedelta(minutes=1)
    clinica = {"id": cita["clinica_id"], "zona_horaria": cita["zona_horaria"]}
    horarios = disponibilidad({"duracion_minutos": duracion}, profesional_id, clinica, dia, cita_id,
                              paciente_id=cita["paciente_id"], mostrar_ocupados=True) if profesional and dia else {}
    return render_template("administrador/reprogramar_cita.html", cita=cita, profesionales=profesionales,
                           profesional=profesional, fecha=fecha, hoy=hoy, limite=hoy+timedelta(days=90), horarios=horarios)


@app.route("/administrador/citas", methods=["GET", "POST"])
def administrador_citas():
    if request.method == "POST":
        cita_id = request.form.get("cita_id", type=int)
        accion = request.form.get("estado")
        if not cita_id or accion not in {"confirmada","reasignar","cancelada","no_asistio","completada"}:
            abort(400)
        try:
            gestionar_cita(cita_id, accion, profesional_id=request.form.get("dermatologo_id", type=int),
                           motivo=request.form.get("motivo", "").strip())
        except ValueError as error:
            flash(str(error), "error")
        else:
            flash("Cita actualizada.", "success")
        return redirect(url_for("administrador_citas", cita=cita_id, _anchor=f"cita-{cita_id}"), 303)


    filtro = request.args.get("estado", "")
    cita_id = request.args.get("cita", type=int)
    lista = consultar("""
        SELECT c.*, s.nombre AS servicio, cl.nombre AS clinica, cl.zona_horaria,
               CONCAT_WS(' ', pu.nombre, pu.apellidos) AS paciente, pu.estado AS estado_paciente,
               CONCAT_WS(' ', du.nombre, du.apellidos) AS profesional, du.estado AS estado_profesional
        FROM cita c JOIN paciente p ON p.id=c.paciente_id JOIN usuario pu ON pu.id=p.usuario_id
        JOIN servicio s ON s.id=c.servicio_id JOIN clinica cl ON cl.id=c.clinica_id
        LEFT JOIN dermatologo d ON d.id=c.dermatologo_id LEFT JOIN usuario du ON du.id=d.usuario_id
        WHERE (%s='' OR c.estado=%s) AND (%s IS NULL OR c.id=%s) ORDER BY c.inicio DESC, c.id DESC
    """, (filtro, filtro, cita_id, cita_id))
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
    lista, paginas = paginar(filtrar_citas(lista, "paciente", "profesional", "servicio"))
    return render_template("administrador/citas.html", citas=lista, filtro=filtro, profesionales=profesionales, paginas=paginas)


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
