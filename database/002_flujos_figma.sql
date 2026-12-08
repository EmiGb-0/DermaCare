-- Ejecutar después de 001_tratamiento_indicacion_revision.sql sobre la misma base.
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
    recomendaciones_anteriores TEXT NULL,
    compartida_en DATETIME NULL,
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
    telefono VARCHAR(25) NULL,
    FOREIGN KEY (usuario_id) REFERENCES usuario (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS aviso (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    usuario_id BIGINT UNSIGNED NOT NULL,
    mensaje VARCHAR(240) NOT NULL,
    fecha DATETIME NOT NULL,
    leido_en DATETIME NULL,
    estado_correo VARCHAR(10) NOT NULL,
    KEY ix_aviso_usuario (usuario_id, fecha, id),
    KEY ix_aviso_correo (estado_correo, id),
    FOREIGN KEY (usuario_id) REFERENCES usuario (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
