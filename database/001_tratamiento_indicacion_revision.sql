-- Ejecutar sobre la base configurada en MYSQL_DB (dermacare por defecto).
CREATE TABLE IF NOT EXISTS tratamiento_indicacion_revision (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    tratamiento_id BIGINT UNSIGNED NOT NULL,
    usuario_id BIGINT UNSIGNED NOT NULL,
    indicaciones_anteriores TEXT NOT NULL,
    frecuencia_anterior VARCHAR(150) NULL,
    fecha_cambio DATETIME(6) NOT NULL,
    KEY ix_indicacion_revision_tratamiento (tratamiento_id, fecha_cambio, id),
    CONSTRAINT fk_indicacion_revision_tratamiento FOREIGN KEY (tratamiento_id) REFERENCES tratamiento (id),
    CONSTRAINT fk_indicacion_revision_usuario FOREIGN KEY (usuario_id) REFERENCES usuario (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
