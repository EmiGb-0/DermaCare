-- DermaCare | MySQL 8.0.16 o posterior
-- Ejecuta el archivo completo desde MySQL Workbench.
-- Los DATETIME de la aplicación se guardan en UTC. Los horarios semanales son locales.
-- Los precios se guardan en centavos de MXN.

CREATE DATABASE IF NOT EXISTS dermacare
    CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

USE dermacare;

CREATE TABLE IF NOT EXISTS usuario (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    nombre VARCHAR(100) NOT NULL,
    apellidos VARCHAR(150) NOT NULL,
    correo VARCHAR(254) NOT NULL,
    hash_contrasena VARCHAR(255) NOT NULL,
    rol VARCHAR(14) COLLATE utf8mb4_bin NOT NULL,
    estado VARCHAR(8) NOT NULL DEFAULT 'activo',
    fecha_registro DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_usuario_correo (correo),
    UNIQUE KEY uq_usuario_id_rol (id, rol),
    CONSTRAINT ck_usuario_nombre CHECK (
        CHAR_LENGTH(TRIM(nombre)) > 0 AND CHAR_LENGTH(TRIM(apellidos)) > 0
    ),
    CONSTRAINT ck_usuario_correo CHECK (
        CHAR_LENGTH(correo) = CHAR_LENGTH(TRIM(correo)) AND CHAR_LENGTH(correo) >= 3
    ),
    CONSTRAINT ck_usuario_hash CHECK (CHAR_LENGTH(TRIM(hash_contrasena)) > 0),
    CONSTRAINT ck_usuario_rol CHECK (rol IN ('administrador', 'paciente', 'dermatologo')),
    CONSTRAINT ck_usuario_estado CHECK (estado IN ('activo', 'inactivo'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS paciente (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    usuario_id BIGINT UNSIGNED NOT NULL,
    rol VARCHAR(14) COLLATE utf8mb4_bin NOT NULL DEFAULT 'paciente',
    tipo_documento VARCHAR(40) NOT NULL,
    numero_documento VARCHAR(64) NOT NULL,
    fecha_nacimiento DATE NOT NULL,
    telefono VARCHAR(25) NOT NULL,
    UNIQUE KEY uq_paciente_usuario (usuario_id),
    UNIQUE KEY uq_paciente_documento (tipo_documento, numero_documento),
    CONSTRAINT ck_paciente_rol CHECK (rol = 'paciente'),
    CONSTRAINT ck_paciente_datos CHECK (
        CHAR_LENGTH(TRIM(tipo_documento)) > 0 AND
        CHAR_LENGTH(TRIM(numero_documento)) > 0 AND CHAR_LENGTH(TRIM(telefono)) > 0
    ),
    CONSTRAINT fk_paciente_usuario FOREIGN KEY (usuario_id, rol) REFERENCES usuario (id, rol)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS dermatologo (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    usuario_id BIGINT UNSIGNED NOT NULL,
    rol VARCHAR(14) COLLATE utf8mb4_bin NOT NULL DEFAULT 'dermatologo',
    cedula_profesional VARCHAR(40) NOT NULL,
    especialidad VARCHAR(120) NOT NULL,
    telefono_profesional VARCHAR(25) NOT NULL,
    UNIQUE KEY uq_dermatologo_usuario (usuario_id),
    UNIQUE KEY uq_dermatologo_cedula (cedula_profesional),
    CONSTRAINT ck_dermatologo_rol CHECK (rol = 'dermatologo'),
    CONSTRAINT ck_dermatologo_datos CHECK (
        CHAR_LENGTH(TRIM(cedula_profesional)) > 0 AND
        CHAR_LENGTH(TRIM(especialidad)) > 0 AND CHAR_LENGTH(TRIM(telefono_profesional)) > 0
    ),
    CONSTRAINT fk_dermatologo_usuario FOREIGN KEY (usuario_id, rol) REFERENCES usuario (id, rol)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS servicio (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    nombre VARCHAR(120) NOT NULL,
    descripcion TEXT,
    duracion_minutos SMALLINT UNSIGNED NOT NULL,
    precio_centavos BIGINT UNSIGNED NOT NULL,
    estado VARCHAR(8) NOT NULL DEFAULT 'activo',
    UNIQUE KEY uq_servicio_nombre (nombre),
    CONSTRAINT ck_servicio_nombre CHECK (CHAR_LENGTH(TRIM(nombre)) > 0),
    CONSTRAINT ck_servicio_duracion CHECK (duracion_minutos > 0),
    CONSTRAINT ck_servicio_estado CHECK (estado IN ('activo', 'inactivo'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS dermatologo_servicio (
    dermatologo_id BIGINT UNSIGNED NOT NULL,
    servicio_id BIGINT UNSIGNED NOT NULL,
    PRIMARY KEY (dermatologo_id, servicio_id),
    KEY ix_dermatologo_servicio_servicio (servicio_id),
    CONSTRAINT fk_dermatologo_servicio_dermatologo FOREIGN KEY (dermatologo_id) REFERENCES dermatologo (id),
    CONSTRAINT fk_dermatologo_servicio_servicio FOREIGN KEY (servicio_id) REFERENCES servicio (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS clinica (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    nombre VARCHAR(150) NOT NULL,
    direccion VARCHAR(255) NOT NULL,
    telefono VARCHAR(25) NOT NULL,
    correo VARCHAR(254) NOT NULL,
    zona_horaria VARCHAR(64) NOT NULL DEFAULT 'America/Mexico_City',
    CONSTRAINT ck_clinica_datos CHECK (
        CHAR_LENGTH(TRIM(nombre)) > 0 AND CHAR_LENGTH(TRIM(direccion)) > 0 AND
        CHAR_LENGTH(TRIM(telefono)) > 0 AND CHAR_LENGTH(TRIM(correo)) > 0 AND
        CHAR_LENGTH(TRIM(zona_horaria)) > 0
    )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Lunes = 1 y domingo = 7. Cada intervalo corresponde a un día.
CREATE TABLE IF NOT EXISTS horario_clinica (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    clinica_id BIGINT UNSIGNED NOT NULL,
    dia_semana TINYINT UNSIGNED NOT NULL,
    hora_apertura TIME NOT NULL,
    hora_cierre TIME NOT NULL,
    UNIQUE KEY uq_horario_clinica_inicio (clinica_id, dia_semana, hora_apertura),
    CONSTRAINT ck_horario_clinica_dia CHECK (dia_semana BETWEEN 1 AND 7),
    CONSTRAINT ck_horario_clinica_horas CHECK (
        hora_apertura >= '00:00:00' AND hora_apertura < hora_cierre AND hora_cierre <= '24:00:00'
    ),
    CONSTRAINT fk_horario_clinica FOREIGN KEY (clinica_id) REFERENCES clinica (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS disponibilidad_dermatologo (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    dermatologo_id BIGINT UNSIGNED NOT NULL,
    dia_semana TINYINT UNSIGNED NOT NULL,
    hora_inicio TIME NOT NULL,
    hora_fin TIME NOT NULL,
    UNIQUE KEY uq_disponibilidad_inicio (dermatologo_id, dia_semana, hora_inicio),
    CONSTRAINT ck_disponibilidad_dia CHECK (dia_semana BETWEEN 1 AND 7),
    CONSTRAINT ck_disponibilidad_horas CHECK (
        hora_inicio >= '00:00:00' AND hora_inicio < hora_fin AND hora_fin <= '24:00:00'
    ),
    CONSTRAINT fk_disponibilidad_dermatologo FOREIGN KEY (dermatologo_id) REFERENCES dermatologo (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS asignacion_paciente (
    paciente_id BIGINT UNSIGNED NOT NULL,
    dermatologo_id BIGINT UNSIGNED NOT NULL,
    fecha_inicio DATE NOT NULL,
    fecha_fin DATE,
    PRIMARY KEY (paciente_id, dermatologo_id, fecha_inicio),
    KEY ix_asignacion_dermatologo (dermatologo_id, paciente_id),
    CONSTRAINT ck_asignacion_fechas CHECK (fecha_fin IS NULL OR fecha_fin >= fecha_inicio),
    CONSTRAINT fk_asignacion_paciente FOREIGN KEY (paciente_id) REFERENCES paciente (id),
    CONSTRAINT fk_asignacion_dermatologo FOREIGN KEY (dermatologo_id) REFERENCES dermatologo (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS cita (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    paciente_id BIGINT UNSIGNED NOT NULL,
    dermatologo_id BIGINT UNSIGNED,
    servicio_id BIGINT UNSIGNED NOT NULL,
    clinica_id BIGINT UNSIGNED NOT NULL,
    inicio DATETIME NOT NULL,
    fin DATETIME NOT NULL,
    motivo TEXT,
    estado VARCHAR(12) NOT NULL DEFAULT 'pendiente',
    fecha_solicitud DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    motivo_cancelacion TEXT,
    KEY ix_cita_paciente_inicio (paciente_id, inicio),
    KEY ix_cita_dermatologo_inicio (dermatologo_id, inicio),
    KEY ix_cita_clinica_inicio (clinica_id, inicio),
    KEY ix_cita_servicio (servicio_id),
    CONSTRAINT ck_cita_intervalo CHECK (fin > inicio),
    CONSTRAINT ck_cita_estado CHECK (
        estado IN ('pendiente', 'confirmada', 'completada', 'cancelada', 'no_asistio')
    ),
    CONSTRAINT ck_cita_profesional CHECK (
        estado IN ('pendiente', 'cancelada') OR dermatologo_id IS NOT NULL
    ),
    CONSTRAINT ck_cita_cancelacion CHECK (
        motivo_cancelacion IS NULL OR (
            estado = 'cancelada' AND CHAR_LENGTH(TRIM(motivo_cancelacion)) > 0
        )
    ),
    CONSTRAINT fk_cita_paciente FOREIGN KEY (paciente_id) REFERENCES paciente (id),
    CONSTRAINT fk_cita_clinica FOREIGN KEY (clinica_id) REFERENCES clinica (id),
    CONSTRAINT fk_cita_servicio FOREIGN KEY (servicio_id) REFERENCES servicio (id),
    CONSTRAINT fk_cita_dermatologo_servicio
        FOREIGN KEY (dermatologo_id, servicio_id) REFERENCES dermatologo_servicio (dermatologo_id, servicio_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS consulta (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    cita_id BIGINT UNSIGNED NOT NULL,
    fecha_atencion DATETIME NOT NULL,
    antecedentes TEXT,
    hallazgos TEXT,
    notas_clinicas TEXT,
    UNIQUE KEY uq_consulta_cita (cita_id),
    CONSTRAINT fk_consulta_cita FOREIGN KEY (cita_id) REFERENCES cita (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS diagnostico (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    consulta_id BIGINT UNSIGNED NOT NULL,
    descripcion TEXT NOT NULL,
    codigo_clinico VARCHAR(32),
    es_principal BOOLEAN NOT NULL DEFAULT FALSE,
    consulta_principal_id BIGINT UNSIGNED GENERATED ALWAYS AS (
        CASE WHEN es_principal = TRUE THEN consulta_id ELSE NULL END
    ) STORED,
    KEY ix_diagnostico_consulta (consulta_id),
    UNIQUE KEY uq_diagnostico_principal (consulta_principal_id),
    CONSTRAINT ck_diagnostico_descripcion CHECK (CHAR_LENGTH(TRIM(descripcion)) > 0),
    CONSTRAINT ck_diagnostico_principal CHECK (es_principal IN (FALSE, TRUE)),
    CONSTRAINT fk_diagnostico_consulta FOREIGN KEY (consulta_id) REFERENCES consulta (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS tratamiento (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    diagnostico_id BIGINT UNSIGNED NOT NULL,
    nombre VARCHAR(150) NOT NULL,
    indicaciones TEXT NOT NULL,
    frecuencia VARCHAR(150),
    fecha_inicio DATE NOT NULL,
    fecha_fin DATE,
    estado VARCHAR(12) NOT NULL DEFAULT 'en_curso',
    CONSTRAINT ck_tratamiento_datos CHECK (
        CHAR_LENGTH(TRIM(nombre)) > 0 AND CHAR_LENGTH(TRIM(indicaciones)) > 0
    ),
    CONSTRAINT ck_tratamiento_fechas CHECK (fecha_fin IS NULL OR fecha_fin >= fecha_inicio),
    CONSTRAINT ck_tratamiento_estado CHECK (estado IN ('en_curso', 'finalizado', 'suspendido')),
    CONSTRAINT fk_tratamiento_diagnostico FOREIGN KEY (diagnostico_id) REFERENCES diagnostico (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS seguimiento (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    tratamiento_id BIGINT UNSIGNED NOT NULL,
    dermatologo_id BIGINT UNSIGNED NOT NULL,
    fecha DATE NOT NULL,
    evolucion TEXT NOT NULL,
    observaciones TEXT,
    proxima_revision DATE,
    KEY ix_seguimiento_tratamiento_fecha (tratamiento_id, fecha),
    CONSTRAINT ck_seguimiento_evolucion CHECK (CHAR_LENGTH(TRIM(evolucion)) > 0),
    CONSTRAINT ck_seguimiento_revision CHECK (proxima_revision IS NULL OR proxima_revision >= fecha),
    CONSTRAINT fk_seguimiento_tratamiento FOREIGN KEY (tratamiento_id) REFERENCES tratamiento (id),
    CONSTRAINT fk_seguimiento_dermatologo FOREIGN KEY (dermatologo_id) REFERENCES dermatologo (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS tratamiento_indicacion_revision (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    tratamiento_id BIGINT UNSIGNED NOT NULL,
    usuario_id BIGINT UNSIGNED NOT NULL,
    indicaciones_anteriores TEXT NOT NULL,
    frecuencia_anterior VARCHAR(150),
    fecha_cambio DATETIME(6) NOT NULL,
    KEY ix_indicacion_revision_tratamiento (tratamiento_id, fecha_cambio, id),
    CONSTRAINT fk_indicacion_revision_tratamiento FOREIGN KEY (tratamiento_id) REFERENCES tratamiento (id),
    CONSTRAINT fk_indicacion_revision_usuario FOREIGN KEY (usuario_id) REFERENCES usuario (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS consulta_detalle (
    consulta_id BIGINT UNSIGNED PRIMARY KEY,
    motivo VARCHAR(500) NOT NULL,
    sintomas TEXT NOT NULL,
    exploracion TEXT NOT NULL,
    FOREIGN KEY (consulta_id) REFERENCES consulta (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS tratamiento_recomendacion (
    tratamiento_id BIGINT UNSIGNED PRIMARY KEY,
    recomendaciones TEXT NOT NULL,
    FOREIGN KEY (tratamiento_id) REFERENCES tratamiento (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS tratamiento_revision_publicacion (
    revision_id BIGINT UNSIGNED PRIMARY KEY,
    recomendaciones_anteriores TEXT,
    compartida_en DATETIME,
    FOREIGN KEY (revision_id) REFERENCES tratamiento_indicacion_revision (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS seguimiento_foto (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    seguimiento_id BIGINT UNSIGNED NOT NULL,
    tipo VARCHAR(16) NOT NULL,
    imagen MEDIUMBLOB NOT NULL,
    autorizado_en DATETIME NOT NULL,
    FOREIGN KEY (seguimiento_id) REFERENCES seguimiento (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS cuenta_preferencia (
    usuario_id BIGINT UNSIGNED PRIMARY KEY,
    avisos_correo BOOLEAN NOT NULL DEFAULT FALSE,
    telefono VARCHAR(25),
    FOREIGN KEY (usuario_id) REFERENCES usuario (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS aviso (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    usuario_id BIGINT UNSIGNED NOT NULL,
    mensaje VARCHAR(240) NOT NULL,
    fecha DATETIME NOT NULL,
    leido_en DATETIME,
    estado_correo VARCHAR(10) NOT NULL,
    KEY ix_aviso_usuario (usuario_id, fecha, id),
    KEY ix_aviso_correo (estado_correo, id),
    FOREIGN KEY (usuario_id) REFERENCES usuario (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

SHOW TABLES;
