"""DermaCare - Panel administrativo conectado a MySQL.

Ejecutar:
    python app.py

La conexión se toma de variables de entorno (con valores por defecto para
Laragon: usuario root sin contraseña y base de datos clinica_dermatologica).
"""

import os
from datetime import date, datetime, timedelta
from functools import wraps

from flask import Flask, flash, redirect, render_template, request, session, url_for
from flask_mysqldb import MySQL
from MySQLdb.cursors import DictCursor
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dermacare-clave-secreta")

app.config["MYSQL_HOST"] = os.environ.get("MYSQL_HOST", "localhost")
app.config["MYSQL_USER"] = os.environ.get("MYSQL_USER", "root")
app.config["MYSQL_PASSWORD"] = os.environ.get("MYSQL_PASSWORD", "")
app.config["MYSQL_DB"] = os.environ.get("MYSQL_DB", "clinica_dermatologica")
app.config["MYSQL_CHARSET"] = "utf8mb4"

mysql = MySQL(app)

MESES = {
    1: "Ene", 2: "Feb", 3: "Mar", 4: "Abr", 5: "May", 6: "Jun",
    7: "Jul", 8: "Ago", 9: "Sep", 10: "Oct", 11: "Nov", 12: "Dic",
}

DIAS = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"]


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------
def get_cursor():
    return mysql.connection.cursor(DictCursor)


def login_required(roles=None):
    """Exige una sesión activa y, opcionalmente, un rol concreto."""

    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            if not session.get("id"):
                flash("Inicia sesión para continuar", "error")
                return redirect(url_for("login"))
            if roles and session.get("rol") not in roles:
                flash("No tienes permisos para acceder a esa sección", "error")
                return redirect(url_for("login"))
            return view(*args, **kwargs)

        return wrapper

    return decorator


@app.template_filter("fecha_corta")
def fecha_corta(value):
    if not value:
        return "—"
    return f"{value.day:02d} {MESES[value.month]} {value.year}"


@app.template_filter("fecha_hora")
def fecha_hora(value):
    if not value:
        return "—"
    return f"{value.day:02d} {MESES[value.month]}, {value.strftime('%H:%M')}"


@app.template_filter("hora")
def hora(value):
    return value.strftime("%H:%M") if value else "—"


@app.template_filter("moneda")
def moneda(value):
    try:
        value = float(value or 0)
    except (TypeError, ValueError):
        return "S/ 0"
    if value.is_integer():
        return f"S/ {value:,.0f}"
    return f"S/ {value:,.2f}"


@app.context_processor
def inject_globals():
    return {
        "anio": datetime.now().year,
        "usuario_sesion": {
            "id": session.get("id"),
            "nombre": session.get("usuario"),
            "rol": session.get("rol"),
        },
    }


# ---------------------------------------------------------------------------
# Autenticación
# ---------------------------------------------------------------------------
@app.route("/", methods=["GET", "POST"])
@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("id") and session.get("rol") == "Administrador":
        return redirect(url_for("administrador_dashboard"))

    if request.method == "POST":
        correo = (request.form.get("correo") or "").strip().lower()
        password = request.form.get("password") or ""

        if not correo or not password:
            flash("Ingresa tu correo y contraseña", "error")
            return redirect(url_for("login"))

        cur = get_cursor()
        try:
            cur.execute(
                """SELECT id, nombre, apellidos, correo, password_hash, rol, estado_cuenta
                   FROM usuarios
                   WHERE correo = %s""",
                (correo,),
            )
            usuario = cur.fetchone()
        finally:
            cur.close()

        password_valida = False
        if usuario:
            try:
                password_valida = check_password_hash(usuario["password_hash"], password)
            except (ValueError, TypeError):
                password_valida = False

        if not usuario or not password_valida:
            flash("Correo o contraseña incorrectos", "error")
            return redirect(url_for("login"))

        if (usuario["estado_cuenta"] or "").lower() != "activo":
            flash("Tu cuenta está inactiva. Contacta al administrador.", "error")
            return redirect(url_for("login"))

        session["id"] = usuario["id"]
        session["usuario"] = f"{usuario['nombre']} {usuario['apellidos']}".strip()
        session["rol"] = usuario["rol"]

        if usuario["rol"] == "Administrador":
            return redirect(url_for("administrador_dashboard"))
        if usuario["rol"] == "Dermatólogo":
            return redirect(url_for("dermatologo_dashboard"))
        return redirect(url_for("paciente_inicio"))

    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("Sesión cerrada correctamente", "ok")
    return redirect(url_for("login"))


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        nombre = (request.form.get("nombre") or "").strip()
        apellidos = (request.form.get("apellidos") or "").strip()
        correo = (request.form.get("correo") or "").strip().lower()
        password = request.form.get("password") or ""
        telefono = (request.form.get("telefono") or "").strip()
        tipo_documento = (request.form.get("tipo_documento") or "DNI").strip()
        numero_documento = (request.form.get("numero_documento") or "").strip()
        fecha_nacimiento = (request.form.get("fecha_nacimiento") or "").strip()

        if not all([nombre, apellidos, correo, password, numero_documento, fecha_nacimiento]):
            flash("Completa todos los campos obligatorios", "error")
            return redirect(url_for("register"))

        cur = get_cursor()
        try:
            cur.execute("SELECT id FROM usuarios WHERE correo = %s", (correo,))
            if cur.fetchone():
                flash("El correo ya está registrado", "error")
                return redirect(url_for("register"))

            cur.execute(
                """INSERT INTO usuarios (nombre, apellidos, correo, password_hash, rol, estado_cuenta)
                   VALUES (%s, %s, %s, %s, 'Paciente', 'activo')""",
                (nombre, apellidos, correo, generate_password_hash(password)),
            )
            usuario_id = cur.lastrowid
            cur.execute(
                """INSERT INTO pacientes (usuario_id, tipo_documento, numero_documento, fecha_nacimiento, telefono)
                   VALUES (%s, %s, %s, %s, %s)""",
                (usuario_id, tipo_documento, numero_documento, fecha_nacimiento, telefono or None),
            )
            mysql.connection.commit()
        except Exception as error:  # noqa: BLE001 - se informa al usuario
            mysql.connection.rollback()
            flash(f"No se pudo crear la cuenta: {error}", "error")
            return redirect(url_for("register"))
        finally:
            cur.close()

        flash("Cuenta creada correctamente. Ya puedes iniciar sesión.", "ok")
        return redirect(url_for("login"))

    return render_template("register.html")


# ---------------------------------------------------------------------------
# Panel administrador
# ---------------------------------------------------------------------------
@app.get("/administrador")
@login_required(roles={"Administrador"})
def administrador_dashboard():
    cur = get_cursor()
    try:
        cur.execute(
            "SELECT COUNT(*) AS total FROM usuarios WHERE rol = 'Paciente' AND estado_cuenta = 'activo'"
        )
        pacientes_activos = cur.fetchone()["total"]

        cur.execute("SELECT COUNT(*) AS total FROM citas WHERE DATE(fecha_inicio) = CURDATE()")
        citas_hoy = cur.fetchone()["total"]

        cur.execute("SELECT COUNT(*) AS total FROM dermatologos")
        total_dermatologos = cur.fetchone()["total"]

        cur.execute(
            """SELECT COALESCE(SUM(s.precio_vigente), 0) AS total
               FROM citas c
               JOIN servicios s ON s.id = c.servicio_id
               WHERE c.estado IN ('Confirmada', 'Atendida')
                 AND DATE_FORMAT(c.fecha_inicio, '%Y-%m') = DATE_FORMAT(CURDATE(), '%Y-%m')"""
        )
        ingresos_mes = cur.fetchone()["total"]

        cur.execute(
            """SELECT c.id, c.fecha_inicio, c.estado,
                      CONCAT(pu.nombre, ' ', pu.apellidos) AS paciente,
                      CONCAT(du.nombre, ' ', du.apellidos) AS medico
               FROM citas c
               JOIN pacientes p ON p.id = c.paciente_id
               JOIN usuarios pu ON pu.id = p.usuario_id
               JOIN dermatologos d ON d.id = c.dermatologo_id
               JOIN usuarios du ON du.id = d.usuario_id
               WHERE c.fecha_inicio >= CURDATE()
               ORDER BY c.fecha_inicio
               LIMIT 5"""
        )
        proximas_citas = cur.fetchall()

        cur.execute(
            """SELECT DATE(fecha_inicio) AS dia, COUNT(*) AS total
               FROM citas
               WHERE fecha_inicio >= DATE_SUB(CURDATE(), INTERVAL 6 DAY)
               GROUP BY DATE(fecha_inicio)"""
        )
        conteo_dias = {fila["dia"]: fila["total"] for fila in cur.fetchall()}
    finally:
        cur.close()

    hoy = date.today()
    actividad = []
    for desplazamiento in range(6, -1, -1):
        dia = hoy - timedelta(days=desplazamiento)
        actividad.append({"etiqueta": DIAS[dia.weekday()], "total": conteo_dias.get(dia, 0)})
    maximo = max((fila["total"] for fila in actividad), default=0) or 1
    for fila in actividad:
        fila["altura"] = max(6, round(fila["total"] * 100 / maximo))

    return render_template(
        "administrador/dashboard.html",
        pacientes_activos=pacientes_activos,
        citas_hoy=citas_hoy,
        total_dermatologos=total_dermatologos,
        ingresos_mes=ingresos_mes,
        proximas_citas=proximas_citas,
        actividad=actividad,
    )


@app.get("/administrador/usuarios")
@login_required(roles={"Administrador"})
def administrador_usuarios():
    cur = get_cursor()
    try:
        cur.execute(
            """SELECT id, nombre, apellidos, correo, rol, estado_cuenta, fecha_registro
               FROM usuarios
               ORDER BY id"""
        )
        usuarios = cur.fetchall()
    finally:
        cur.close()

    resumen = {
        "total": len(usuarios),
        "activos": sum(1 for u in usuarios if (u["estado_cuenta"] or "").lower() == "activo"),
    }
    resumen["inactivos"] = resumen["total"] - resumen["activos"]
    return render_template("administrador/usuarios.html", usuarios=usuarios, resumen=resumen)


@app.get("/administrador/pacientes")
@login_required(roles={"Administrador"})
def administrador_pacientes():
    cur = get_cursor()
    try:
        cur.execute(
            """SELECT p.id, p.tipo_documento, p.numero_documento, p.telefono,
                      p.fecha_nacimiento, u.nombre, u.apellidos, u.correo,
                      u.estado_cuenta, u.fecha_registro,
                      (SELECT MAX(c.fecha_inicio) FROM citas c WHERE c.paciente_id = p.id) AS ultima_cita,
                      (SELECT COUNT(*)
                         FROM tratamientos t
                         JOIN diagnosticos dg ON dg.id = t.diagnostico_id
                         JOIN consultas co ON co.id = dg.consulta_id
                         JOIN citas ci ON ci.id = co.cita_id
                        WHERE ci.paciente_id = p.id AND t.estado = 'activo') AS tratamientos_activos
               FROM pacientes p
               JOIN usuarios u ON u.id = p.usuario_id
               ORDER BY p.id"""
        )
        pacientes = cur.fetchall()
    finally:
        cur.close()

    for paciente in pacientes:
        if paciente["tratamientos_activos"]:
            paciente["estado"] = "En tratamiento"
        elif (paciente["estado_cuenta"] or "").lower() != "activo":
            paciente["estado"] = "Inactivo"
        else:
            paciente["estado"] = "Activo"

    hoy = date.today()
    resumen = {
        "registrados": len(pacientes),
        "nuevos_mes": sum(
            1
            for p in pacientes
            if p["fecha_registro"]
            and p["fecha_registro"].year == hoy.year
            and p["fecha_registro"].month == hoy.month
        ),
        "en_tratamiento": sum(1 for p in pacientes if p["estado"] == "En tratamiento"),
    }
    return render_template("administrador/pacientes.html", pacientes=pacientes, resumen=resumen)


@app.get("/administrador/dermatologos")
@login_required(roles={"Administrador"})
def administrador_dermatologos():
    cur = get_cursor()
    try:
        cur.execute(
            """SELECT d.id, d.cedula_profesional, d.especialidad, d.telefono_profesional, d.estado,
                      u.nombre, u.apellidos, u.correo, u.estado_cuenta
               FROM dermatologos d
               JOIN usuarios u ON u.id = d.usuario_id
               ORDER BY d.id"""
        )
        dermatologos = cur.fetchall()
    finally:
        cur.close()

    for dermatologo in dermatologos:
        dermatologo["iniciales"] = (
            (dermatologo["nombre"][:1] + dermatologo["apellidos"][:1]).upper()
            if dermatologo["nombre"] and dermatologo["apellidos"]
            else "DR"
        )
        estado = (dermatologo.get("estado") or "Disponible").lower()
        if estado == "disponible":
            dermatologo["estado_color"] = "bg-emerald-500"
        elif estado == "en consulta":
            dermatologo["estado_color"] = "bg-amber-500"
        else:
            dermatologo["estado_color"] = "bg-slate-400"
    return render_template("administrador/dermatologos.html", dermatologos=dermatologos)


@app.get("/administrador/citas")
@login_required(roles={"Administrador"})
def administrador_citas():
    cur = get_cursor()
    try:
        cur.execute(
            """SELECT c.id, c.fecha_inicio, c.fecha_fin, c.motivo, c.estado,
                      CONCAT(pu.nombre, ' ', pu.apellidos) AS paciente,
                      CONCAT(du.nombre, ' ', du.apellidos) AS medico,
                      s.nombre AS servicio, s.precio_vigente
               FROM citas c
               JOIN pacientes p ON p.id = c.paciente_id
               JOIN usuarios pu ON pu.id = p.usuario_id
               JOIN dermatologos d ON d.id = c.dermatologo_id
               JOIN usuarios du ON du.id = d.usuario_id
               JOIN servicios s ON s.id = c.servicio_id
               ORDER BY c.fecha_inicio DESC"""
        )
        citas = cur.fetchall()

        cur.execute(
            """SELECT d.id, CONCAT(u.nombre, ' ', u.apellidos) AS nombre
               FROM dermatologos d
               JOIN usuarios u ON u.id = d.usuario_id
               ORDER BY u.nombre"""
        )
        dermatologos = cur.fetchall()
    finally:
        cur.close()

    resumen = {
        "total": len(citas),
        "confirmadas": sum(1 for c in citas if c["estado"] == "Confirmada"),
        "pendientes": sum(1 for c in citas if c["estado"] == "Pendiente"),
        "canceladas": sum(1 for c in citas if c["estado"] == "Cancelada"),
    }
    return render_template(
        "administrador/citas.html", citas=citas, resumen=resumen, dermatologos=dermatologos
    )


@app.get("/administrador/servicios")
@login_required(roles={"Administrador"})
def administrador_servicios():
    cur = get_cursor()
    try:
        cur.execute(
            """SELECT id, nombre, descripcion, duracion_minutos, precio_vigente, estado
               FROM servicios
               ORDER BY id"""
        )
        servicios = cur.fetchall()
    finally:
        cur.close()
    return render_template("administrador/servicios.html", servicios=servicios)


@app.get("/administrador/reportes")
@login_required(roles={"Administrador"})
def administrador_reportes():
    cur = get_cursor()
    try:
        cur.execute("SELECT COUNT(*) AS total FROM citas")
        citas_totales = cur.fetchone()["total"]

        cur.execute(
            """SELECT COUNT(*) AS total
               FROM usuarios
               WHERE rol = 'Paciente'
                 AND DATE_FORMAT(fecha_registro, '%Y-%m') = DATE_FORMAT(CURDATE(), '%Y-%m')"""
        )
        nuevos_pacientes = cur.fetchone()["total"]

        cur.execute(
            """SELECT COALESCE(SUM(s.precio_vigente), 0) AS total
               FROM citas c
               JOIN servicios s ON s.id = c.servicio_id
               WHERE c.estado IN ('Confirmada', 'Atendida')
                 AND DATE_FORMAT(c.fecha_inicio, '%Y-%m') = DATE_FORMAT(CURDATE(), '%Y-%m')"""
        )
        ingresos = cur.fetchone()["total"]

        cur.execute(
            """SELECT d.especialidad AS nombre, COUNT(*) AS total
               FROM citas c
               JOIN dermatologos d ON d.id = c.dermatologo_id
               GROUP BY d.especialidad
               ORDER BY total DESC"""
        )
        especialidades = cur.fetchall()

        cur.execute(
            """SELECT s.nombre, COUNT(*) AS total
               FROM citas c
               JOIN servicios s ON s.id = c.servicio_id
               GROUP BY s.id, s.nombre
               ORDER BY total DESC
               LIMIT 4"""
        )
        top_servicios = cur.fetchall()
    finally:
        cur.close()

    max_especialidad = max((fila["total"] for fila in especialidades), default=0) or 1
    for fila in especialidades:
        fila["porcentaje"] = round(fila["total"] * 100 / max_especialidad)

    return render_template(
        "administrador/reportes.html",
        citas_totales=citas_totales,
        nuevos_pacientes=nuevos_pacientes,
        ingresos=ingresos,
        especialidades=especialidades,
        top_servicios=top_servicios,
    )


@app.route("/administrador/configuracion", methods=["GET", "POST"])
@login_required(roles={"Administrador"})
def administrador_configuracion():
    cur = get_cursor()
    try:
        if request.method == "POST":
            nombre = (request.form.get("nombre") or "").strip()
            direccion = (request.form.get("direccion") or "").strip()
            telefono = (request.form.get("telefono") or "").strip()
            correo = (request.form.get("correo") or "").strip()

            cur.execute("SELECT id FROM clinicas ORDER BY id LIMIT 1")
            clinica = cur.fetchone()

            if clinica:
                cur.execute(
                    """UPDATE clinicas
                       SET nombre = %s, direccion = %s, telefono = %s, correo = %s
                       WHERE id = %s""",
                    (nombre, direccion, telefono or None, correo or None, clinica["id"]),
                )
            else:
                cur.execute(
                    """INSERT INTO clinicas (nombre, direccion, telefono, correo)
                       VALUES (%s, %s, %s, %s)""",
                    (nombre, direccion, telefono or None, correo or None),
                )
            mysql.connection.commit()
            flash("Configuración guardada correctamente", "ok")
            return redirect(url_for("administrador_configuracion"))

        cur.execute(
            "SELECT id, nombre, direccion, telefono, correo FROM clinicas ORDER BY id LIMIT 1"
        )
        clinica = cur.fetchone()
    finally:
        cur.close()

    return render_template("administrador/configuracion.html", clinica=clinica)


# ---------------------------------------------------------------------------
# Vistas de paciente y dermatólogo (plantillas del proyecto)
# ---------------------------------------------------------------------------
@app.get("/paciente")
def paciente_inicio():
    return render_template("paciente/inicio.html")


@app.get("/paciente/servicios")
def paciente_servicios():
    return render_template("paciente/servicios.html")


@app.get("/paciente/citas/nueva")
def paciente_solicitar_cita():
    return render_template("paciente/solicitar_cita.html")


@app.get("/paciente/citas")
def paciente_citas():
    return render_template("paciente/citas.html")


@app.get("/paciente/citas/historial")
def paciente_historial_citas():
    return render_template("paciente/historial_citas.html")


@app.get("/paciente/tratamientos")
def paciente_tratamientos():
    return render_template("paciente/tratamientos.html")


@app.get("/paciente/perfil")
def paciente_perfil():
    return render_template("paciente/perfil.html")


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


if __name__ == "__main__":
    app.run(debug=True, port=5000)
