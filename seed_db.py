"""Crea/actualiza la base de datos de DermaCare y carga los datos de las
interfaces (usuarios, pacientes, dermatólogos, servicios y citas).

Uso:
    python seed_db.py

Toma la conexión de las mismas variables de entorno que app.py:
    MYSQL_HOST, MYSQL_USER, MYSQL_PASSWORD, MYSQL_DB

Cuenta de administrador creada:
    sofia.vargas@dermacare.com / admin123
"""

import os
from datetime import date, datetime, time, timedelta

import MySQLdb
from werkzeug.security import generate_password_hash

HOST = os.environ.get("MYSQL_HOST", "localhost")
USER = os.environ.get("MYSQL_USER", "root")
PASSWORD = os.environ.get("MYSQL_PASSWORD", "")
DATABASE = os.environ.get("MYSQL_DB", "clinica_dermatologica")

TABLAS = [
    "seguimientos",
    "tratamientos",
    "diagnosticos",
    "consultas",
    "citas",
    "asignacion_paciente",
    "dermatologo_servicio",
    "disponibilidad_dermatologo",
    "horarios_clinica",
    "pacientes",
    "dermatologos",
    "servicios",
    "clinicas",
    "usuarios",
]

DDL = [
    """
    CREATE TABLE IF NOT EXISTS usuarios (
        id INT NOT NULL AUTO_INCREMENT,
        nombre VARCHAR(100) NOT NULL,
        apellidos VARCHAR(100) NOT NULL,
        correo VARCHAR(150) NOT NULL,
        password_hash VARCHAR(255) NOT NULL,
        rol VARCHAR(30) NOT NULL,
        estado_cuenta VARCHAR(20) NOT NULL DEFAULT 'activo',
        fecha_registro DATETIME DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (id),
        UNIQUE KEY correo (correo)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS pacientes (
        id INT NOT NULL AUTO_INCREMENT,
        usuario_id INT NOT NULL,
        tipo_documento VARCHAR(30) NOT NULL,
        numero_documento VARCHAR(50) NOT NULL,
        fecha_nacimiento DATE NOT NULL,
        telefono VARCHAR(20) DEFAULT NULL,
        PRIMARY KEY (id),
        KEY usuario_id (usuario_id),
        CONSTRAINT pacientes_ibfk_1 FOREIGN KEY (usuario_id) REFERENCES usuarios (id) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS dermatologos (
        id INT NOT NULL AUTO_INCREMENT,
        usuario_id INT NOT NULL,
        cedula_profesional VARCHAR(50) NOT NULL,
        especialidad VARCHAR(100) NOT NULL,
        telefono_profesional VARCHAR(20) DEFAULT NULL,
        estado VARCHAR(30) NOT NULL DEFAULT 'Disponible',
        PRIMARY KEY (id),
        KEY usuario_id (usuario_id),
        CONSTRAINT dermatologos_ibfk_1 FOREIGN KEY (usuario_id) REFERENCES usuarios (id) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS servicios (
        id INT NOT NULL AUTO_INCREMENT,
        nombre VARCHAR(100) NOT NULL,
        descripcion TEXT,
        duracion_minutos INT NOT NULL,
        precio_vigente DECIMAL(10,2) NOT NULL,
        estado VARCHAR(20) NOT NULL DEFAULT 'activo',
        PRIMARY KEY (id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS citas (
        id INT NOT NULL AUTO_INCREMENT,
        paciente_id INT NOT NULL,
        dermatologo_id INT NOT NULL,
        servicio_id INT NOT NULL,
        fecha_inicio DATETIME NOT NULL,
        fecha_fin DATETIME NOT NULL,
        motivo TEXT,
        estado VARCHAR(30) NOT NULL,
        fecha_solicitud DATETIME DEFAULT CURRENT_TIMESTAMP,
        motivo_cancelacion TEXT,
        PRIMARY KEY (id),
        KEY paciente_id (paciente_id),
        KEY dermatologo_id (dermatologo_id),
        KEY servicio_id (servicio_id),
        CONSTRAINT citas_ibfk_1 FOREIGN KEY (paciente_id) REFERENCES pacientes (id),
        CONSTRAINT citas_ibfk_2 FOREIGN KEY (dermatologo_id) REFERENCES dermatologos (id),
        CONSTRAINT citas_ibfk_3 FOREIGN KEY (servicio_id) REFERENCES servicios (id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS consultas (
        id INT NOT NULL AUTO_INCREMENT,
        cita_id INT NOT NULL,
        fecha_atencion DATETIME NOT NULL,
        antecedentes TEXT,
        hallazgos TEXT,
        notas_clinicas TEXT,
        PRIMARY KEY (id),
        KEY cita_id (cita_id),
        CONSTRAINT consultas_ibfk_1 FOREIGN KEY (cita_id) REFERENCES citas (id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS diagnosticos (
        id INT NOT NULL AUTO_INCREMENT,
        consulta_id INT NOT NULL,
        descripcion TEXT NOT NULL,
        codigo_clinico VARCHAR(30) DEFAULT NULL,
        es_principal TINYINT(1) NOT NULL DEFAULT '1',
        PRIMARY KEY (id),
        KEY consulta_id (consulta_id),
        CONSTRAINT diagnosticos_ibfk_1 FOREIGN KEY (consulta_id) REFERENCES consultas (id) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS tratamientos (
        id INT NOT NULL AUTO_INCREMENT,
        diagnostico_id INT NOT NULL,
        nombre_medicamento_procedimiento VARCHAR(150) NOT NULL,
        indicaciones TEXT NOT NULL,
        frecuencia VARCHAR(100) NOT NULL,
        fecha_inicio DATE NOT NULL,
        fecha_fin DATE DEFAULT NULL,
        estado VARCHAR(30) NOT NULL,
        PRIMARY KEY (id),
        KEY diagnostico_id (diagnostico_id),
        CONSTRAINT tratamientos_ibfk_1 FOREIGN KEY (diagnostico_id) REFERENCES diagnosticos (id) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS seguimientos (
        id INT NOT NULL AUTO_INCREMENT,
        tratamiento_id INT NOT NULL,
        dermatologo_id INT NOT NULL,
        fecha DATETIME NOT NULL,
        evolucion TEXT NOT NULL,
        observaciones TEXT,
        proxima_revision DATE DEFAULT NULL,
        PRIMARY KEY (id),
        KEY tratamiento_id (tratamiento_id),
        KEY dermatologo_id (dermatologo_id),
        CONSTRAINT seguimientos_ibfk_1 FOREIGN KEY (tratamiento_id) REFERENCES tratamientos (id) ON DELETE CASCADE,
        CONSTRAINT seguimientos_ibfk_2 FOREIGN KEY (dermatologo_id) REFERENCES dermatologos (id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS clinicas (
        id INT NOT NULL AUTO_INCREMENT,
        nombre VARCHAR(100) NOT NULL,
        direccion VARCHAR(255) NOT NULL,
        telefono VARCHAR(20) DEFAULT NULL,
        correo VARCHAR(150) DEFAULT NULL,
        zona_horaria VARCHAR(50) DEFAULT 'America/Mexico_City',
        PRIMARY KEY (id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS horarios_clinica (
        id INT NOT NULL AUTO_INCREMENT,
        clinica_id INT NOT NULL,
        dia_semana VARCHAR(15) NOT NULL,
        hora_apertura TIME NOT NULL,
        hora_cierre TIME NOT NULL,
        PRIMARY KEY (id),
        KEY clinica_id (clinica_id),
        CONSTRAINT horarios_clinica_ibfk_1 FOREIGN KEY (clinica_id) REFERENCES clinicas (id) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS disponibilidad_dermatologo (
        id INT NOT NULL AUTO_INCREMENT,
        dermatologo_id INT NOT NULL,
        dia_semana VARCHAR(15) NOT NULL,
        hora_inicio TIME NOT NULL,
        hora_fin TIME NOT NULL,
        PRIMARY KEY (id),
        KEY dermatologo_id (dermatologo_id),
        CONSTRAINT disponibilidad_dermatologo_ibfk_1 FOREIGN KEY (dermatologo_id) REFERENCES dermatologos (id) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS dermatologo_servicio (
        dermatologo_id INT NOT NULL,
        servicio_id INT NOT NULL,
        PRIMARY KEY (dermatologo_id, servicio_id),
        KEY servicio_id (servicio_id),
        CONSTRAINT dermatologo_servicio_ibfk_1 FOREIGN KEY (dermatologo_id) REFERENCES dermatologos (id) ON DELETE CASCADE,
        CONSTRAINT dermatologo_servicio_ibfk_2 FOREIGN KEY (servicio_id) REFERENCES servicios (id) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS asignacion_paciente (
        id INT NOT NULL AUTO_INCREMENT,
        paciente_id INT NOT NULL,
        dermatologo_id INT NOT NULL,
        fecha_inicio DATE NOT NULL,
        fecha_fin DATE DEFAULT NULL,
        PRIMARY KEY (id),
        KEY paciente_id (paciente_id),
        KEY dermatologo_id (dermatologo_id),
        CONSTRAINT asignacion_paciente_ibfk_1 FOREIGN KEY (paciente_id) REFERENCES pacientes (id),
        CONSTRAINT asignacion_paciente_ibfk_2 FOREIGN KEY (dermatologo_id) REFERENCES dermatologos (id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
    """,
]

USUARIOS = [
    # nombre, apellidos, correo, rol, estado, fecha_registro, password
    ("Ana", "Torres", "ana.torres@dermacare.com", "Dermatólogo", "activo", "2026-03-12", "demo123"),
    ("Luis", "Méndez", "luis.mendez@dermacare.com", "Dermatólogo", "activo", "2026-02-28", "demo123"),
    ("María", "González", "maria.gonzalez@correo.com", "Paciente", "activo", "2026-04-05", "demo123"),
    ("Carlos", "Ramírez", "carlos.ramirez@correo.com", "Paciente", "inactivo", "2026-01-19", "demo123"),
    ("Sofía", "Vargas", "sofia.vargas@dermacare.com", "Administrador", "activo", "2025-11-02", "admin123"),
    ("Lucía", "Fernández", "lucia.fernandez@correo.com", "Paciente", "activo", "2026-05-10", "demo123"),
    ("Jorge", "Pérez", "jorge.perez@correo.com", "Paciente", "activo", "2026-06-02", "demo123"),
    ("Valeria", "Ruiz", "valeria.ruiz@correo.com", "Paciente", "inactivo", "2026-07-28", "demo123"),
    ("Diego", "Herrera", "diego.herrera@dermacare.com", "Dermatólogo", "activo", "2026-03-20", "demo123"),
    ("Elena", "Ruiz", "elena.ruiz@dermacare.com", "Dermatólogo", "activo", "2026-04-14", "demo123"),
    ("Pablo", "Silva", "pablo.silva@dermacare.com", "Dermatólogo", "activo", "2026-05-06", "demo123"),
]

DERMATOLOGOS = [
    # correo, cedula, especialidad, telefono, estado
    ("ana.torres@dermacare.com", "CMP-10001", "Dermatología clínica", "987 111 222", "Disponible"),
    ("luis.mendez@dermacare.com", "CMP-10002", "Dermatología quirúrgica", "987 222 333", "En consulta"),
    ("sofia.vargas@dermacare.com", "CMP-10003", "Dermatología pediátrica", "987 333 444", "Disponible"),
    ("diego.herrera@dermacare.com", "CMP-10004", "Dermatología estética", "987 444 555", "Fuera de turno"),
    ("elena.ruiz@dermacare.com", "CMP-10005", "Oncología dermatológica", "987 555 666", "Disponible"),
    ("pablo.silva@dermacare.com", "CMP-10006", "Tricología", "987 666 777", "En consulta"),
]

PACIENTES = [
    # correo, tipo_documento, numero_documento, fecha_nacimiento, telefono
    ("maria.gonzalez@correo.com", "DNI", "12345678", "1992-06-15", "987 654 321"),
    ("carlos.ramirez@correo.com", "DNI", "87654321", "1985-02-20", "912 345 678"),
    ("lucia.fernandez@correo.com", "DNI", "45678912", "1998-09-30", "998 112 233"),
    ("jorge.perez@correo.com", "DNI", "23456789", "1979-12-11", "944 556 677"),
    ("valeria.ruiz@correo.com", "DNI", "11223344", "2001-03-08", "933 221 445"),
]

SERVICIOS = [
    ("Consulta dermatológica", "Evaluación general de la piel, cabello y uñas.", 30, 80.00),
    ("Tratamiento de acné", "Protocolo personalizado para el control del acné.", 45, 150.00),
    ("Láser y luz pulsada", "Rejuvenecimiento y eliminación de manchas.", 60, 220.00),
    ("Biopsia de piel", "Análisis de lesiones sospechosas.", 30, 180.00),
    ("Tratamiento de uñas", "Cuidado de uñas y infecciones fúngicas.", 40, 95.00),
    ("Control pediátrico", "Atención dermatológica para niños.", 30, 100.00),
]

DIAS_LABORABLES = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes"]


def conectar(con_base=True):
    argumentos = dict(host=HOST, user=USER, passwd=PASSWORD, charset="utf8mb4")
    if con_base:
        argumentos["db"] = DATABASE
    return MySQLdb.connect(**argumentos)


def asegurar_columna_estado(cursor):
    cursor.execute(
        """SELECT COUNT(*) FROM information_schema.COLUMNS
           WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'dermatologos' AND COLUMN_NAME = 'estado'""",
        (DATABASE,),
    )
    if cursor.fetchone()[0] == 0:
        cursor.execute(
            "ALTER TABLE dermatologos ADD COLUMN estado VARCHAR(30) NOT NULL DEFAULT 'Disponible'"
        )
        print("  + Columna 'estado' agregada a dermatologos")


def cargar_datos(cursor):
    # Usuarios
    ids_usuarios = {}
    for nombre, apellidos, correo, rol, estado, fecha, password in USUARIOS:
        cursor.execute(
            """INSERT INTO usuarios (nombre, apellidos, correo, password_hash, rol, estado_cuenta, fecha_registro)
               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
            (
                nombre,
                apellidos,
                correo,
                generate_password_hash(password),
                rol,
                estado,
                datetime.strptime(fecha, "%Y-%m-%d"),
            ),
        )
        ids_usuarios[correo] = cursor.lastrowid

    # Dermatólogos
    ids_dermatologos = {}
    for correo, cedula, especialidad, telefono, estado in DERMATOLOGOS:
        cursor.execute(
            """INSERT INTO dermatologos (usuario_id, cedula_profesional, especialidad, telefono_profesional, estado)
               VALUES (%s, %s, %s, %s, %s)""",
            (ids_usuarios[correo], cedula, especialidad, telefono, estado),
        )
        ids_dermatologos[correo] = cursor.lastrowid

    # Pacientes
    ids_pacientes = {}
    for correo, tipo, numero, nacimiento, telefono in PACIENTES:
        cursor.execute(
            """INSERT INTO pacientes (usuario_id, tipo_documento, numero_documento, fecha_nacimiento, telefono)
               VALUES (%s, %s, %s, %s, %s)""",
            (ids_usuarios[correo], tipo, numero, nacimiento, telefono),
        )
        ids_pacientes[correo] = cursor.lastrowid

    # Servicios
    ids_servicios = {}
    for nombre, descripcion, duracion, precio in SERVICIOS:
        cursor.execute(
            """INSERT INTO servicios (nombre, descripcion, duracion_minutos, precio_vigente, estado)
               VALUES (%s, %s, %s, %s, 'activo')""",
            (nombre, descripcion, duracion, precio),
        )
        ids_servicios[nombre] = cursor.lastrowid

    # Clínica y horarios
    cursor.execute(
        """INSERT INTO clinicas (nombre, direccion, telefono, correo, zona_horaria)
           VALUES ('DermaCare', 'Av. Principal 123, Lima', '(01) 234-5678',
                   'contacto@dermacare.com', 'America/Lima')"""
    )
    clinica_id = cursor.lastrowid
    for dia in DIAS_LABORABLES:
        cursor.execute(
            """INSERT INTO horarios_clinica (clinica_id, dia_semana, hora_apertura, hora_cierre)
               VALUES (%s, %s, %s, %s)""",
            (clinica_id, dia, time(8, 0), time(18, 0)),
        )
    cursor.execute(
        """INSERT INTO horarios_clinica (clinica_id, dia_semana, hora_apertura, hora_cierre)
           VALUES (%s, 'Sábado', %s, %s)""",
        (clinica_id, time(8, 0), time(13, 0)),
    )

    # Disponibilidad y servicios por dermatólogo
    todos_los_servicios = list(ids_servicios.values())
    for indice, (correo, dermatologo_id) in enumerate(ids_dermatologos.items()):
        for dia in DIAS_LABORABLES:
            cursor.execute(
                """INSERT INTO disponibilidad_dermatologo
                   (dermatologo_id, dia_semana, hora_inicio, hora_fin)
                   VALUES (%s, %s, %s, %s)""",
                (dermatologo_id, dia, time(9, 0), time(18, 0)),
            )
        for servicio_id in todos_los_servicios[indice % 3:]:
            cursor.execute(
                "INSERT INTO dermatologo_servicio (dermatologo_id, servicio_id) VALUES (%s, %s)",
                (dermatologo_id, servicio_id),
            )

    # Citas (relativas a hoy para que el panel muestre actividad real)
    hoy = date.today()
    manana = hoy + timedelta(days=1)

    def momento(dia, hora, minuto=0):
        return datetime.combine(dia, time(hora, minuto))

    citas = [
        # paciente, dermatologo, servicio, inicio, fin, motivo, estado
        ("maria.gonzalez@correo.com", "ana.torres@dermacare.com", "Consulta dermatológica",
         momento(hoy, 9, 0), momento(hoy, 9, 30), "Control de acné", "Confirmada"),
        ("carlos.ramirez@correo.com", "luis.mendez@dermacare.com", "Biopsia de piel",
         momento(hoy, 9, 30), momento(hoy, 10, 0), "Revisión de lunares", "Pendiente"),
        ("lucia.fernandez@correo.com", "ana.torres@dermacare.com", "Consulta dermatológica",
         momento(hoy, 10, 15), momento(hoy, 10, 45), "Consulta general", "Confirmada"),
        ("jorge.perez@correo.com", "sofia.vargas@dermacare.com", "Láser y luz pulsada",
         momento(hoy, 11, 0), momento(hoy, 12, 0), "Tratamiento láser", "Cancelada"),
        ("valeria.ruiz@correo.com", "luis.mendez@dermacare.com", "Tratamiento de uñas",
         momento(manana, 8, 45), momento(manana, 9, 25), "Control post-tratamiento", "Confirmada"),
        ("maria.gonzalez@correo.com", "ana.torres@dermacare.com", "Tratamiento de acné",
         momento(hoy - timedelta(days=8), 15, 0), momento(hoy - timedelta(days=8), 15, 45),
         "Seguimiento de tratamiento", "Atendida"),
        ("lucia.fernandez@correo.com", "sofia.vargas@dermacare.com", "Control pediátrico",
         momento(hoy - timedelta(days=15), 12, 0), momento(hoy - timedelta(days=15), 12, 30),
         "Control de dermatitis", "Atendida"),
    ]

    ids_citas = []
    for paciente, dermatologo, servicio, inicio, fin, motivo, estado in citas:
        cursor.execute(
            """INSERT INTO citas
               (paciente_id, dermatologo_id, servicio_id, fecha_inicio, fecha_fin, motivo, estado,
                fecha_solicitud, motivo_cancelacion)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                ids_pacientes[paciente],
                ids_dermatologos[dermatologo],
                ids_servicios[servicio],
                inicio,
                fin,
                motivo,
                estado,
                inicio - timedelta(days=3),
                "El paciente reprogramó la cita" if estado == "Cancelada" else None,
            ),
        )
        ids_citas.append(cursor.lastrowid)

    # Asignaciones de pacientes a dermatólogos
    asignaciones = [
        ("maria.gonzalez@correo.com", "ana.torres@dermacare.com"),
        ("lucia.fernandez@correo.com", "ana.torres@dermacare.com"),
        ("carlos.ramirez@correo.com", "luis.mendez@dermacare.com"),
        ("valeria.ruiz@correo.com", "luis.mendez@dermacare.com"),
        ("jorge.perez@correo.com", "sofia.vargas@dermacare.com"),
    ]
    for paciente, dermatologo in asignaciones:
        cursor.execute(
            """INSERT INTO asignacion_paciente (paciente_id, dermatologo_id, fecha_inicio, fecha_fin)
               VALUES (%s, %s, %s, NULL)""",
            (ids_pacientes[paciente], ids_dermatologos[dermatologo], hoy - timedelta(days=30)),
        )

    # Consultas, diagnósticos y tratamientos
    consultas = [
        # cita_index, antecedentes, hallazgos, notas, diagnostico, codigo, tratamiento, indicaciones, frecuencia, estado
        (0, "Sin antecedentes de alergias.", "Lesiones inflamatorias en zona facial.",
         "Se inicia tratamiento tópico.", "Acné vulgar grado II", "L70.0",
         "Peróxido de benzoilo 5%", "Aplicar sobre la zona afectada por la noche.",
         "Cada 24 horas", "activo"),
        (2, "Antecedentes familiares de atopia.", "Placas eritematosas en brazos.",
         "Se recomienda hidratación constante.", "Dermatitis atópica", "L20.9",
         "Hidrocortisona 1%", "Aplicar capa fina dos veces al día.", "Cada 12 horas", "activo"),
        (5, "Acné en tratamiento.", "Mejoría parcial de las lesiones.",
         "Continuar con el mismo esquema.", "Acné vulgar grado I", "L70.1",
         "Gel limpiador facial", "Lavar el rostro por la mañana y noche.", "Cada 12 horas", "activo"),
        (6, "Dermatitis atópica en control.", "Piel sin lesiones activas.",
         "Alta dermatológica.", "Dermatitis atópica en remisión", "L20.9",
         "Crema emoliente", "Uso diario después de la ducha.", "Cada 24 horas", "finalizado"),
    ]

    for indice, antecedentes, hallazgos, notas, diagnostico, codigo, tratamiento, indicaciones, frecuencia, estado in consultas:
        cita_id = ids_citas[indice]
        cursor.execute(
            """INSERT INTO consultas (cita_id, fecha_atencion, antecedentes, hallazgos, notas_clinicas)
               VALUES (%s, %s, %s, %s, %s)""",
            (cita_id, datetime.combine(hoy - timedelta(days=8), time(15, 45)), antecedentes, hallazgos, notas),
        )
        consulta_id = cursor.lastrowid
        cursor.execute(
            """INSERT INTO diagnosticos (consulta_id, descripcion, codigo_clinico, es_principal)
               VALUES (%s, %s, %s, 1)""",
            (consulta_id, diagnostico, codigo),
        )
        diagnostico_id = cursor.lastrowid
        cursor.execute(
            """INSERT INTO tratamientos
               (diagnostico_id, nombre_medicamento_procedimiento, indicaciones, frecuencia,
                fecha_inicio, fecha_fin, estado)
               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
            (
                diagnostico_id,
                tratamiento,
                indicaciones,
                frecuencia,
                hoy - timedelta(days=20),
                hoy + timedelta(days=20) if estado == "activo" else hoy - timedelta(days=1),
                estado,
            ),
        )
        tratamiento_id = cursor.lastrowid

        if indice == 0:
            cursor.execute(
                """INSERT INTO seguimientos
                   (tratamiento_id, dermatologo_id, fecha, evolucion, observaciones, proxima_revision)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (
                    tratamiento_id,
                    ids_dermatologos["ana.torres@dermacare.com"],
                    datetime.combine(hoy - timedelta(days=5), time(10, 0)),
                    "Evolución favorable, disminución de lesiones.",
                    "Continuar tratamiento y evitar exposición solar.",
                    hoy + timedelta(days=20),
                ),
            )


def main():
    print(f"Conectando a MySQL en {HOST} como {USER}...")
    conexion = conectar(con_base=False)
    cursor = conexion.cursor()
    try:
        cursor.execute(
            f"CREATE DATABASE IF NOT EXISTS `{DATABASE}` "
            "CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
        )
        cursor.execute(f"USE `{DATABASE}`")

        print("Creando estructura de tablas (si no existe)...")
        for sentencia in DDL:
            cursor.execute(sentencia)
        asegurar_columna_estado(cursor)

        print("Limpiando datos anteriores...")
        cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
        for tabla in TABLAS:
            cursor.execute(f"TRUNCATE TABLE `{tabla}`")
        cursor.execute("SET FOREIGN_KEY_CHECKS = 1")

        print("Cargando datos de las interfaces...")
        cargar_datos(cursor)
        conexion.commit()
    except Exception:
        conexion.rollback()
        raise
    finally:
        cursor.close()
        conexion.close()

    print("\n¡Base de datos actualizada correctamente!")
    print(f"  Base de datos: {DATABASE}")
    print("  Administrador: sofia.vargas@dermacare.com / admin123")
    print("  Demás usuarios: <correo> / demo123")


if __name__ == "__main__":
    main()
