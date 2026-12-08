# DermaCare

Proyecto Flask con portal de pacientes y panel de administración. Ambos usan la base MySQL `dermacare` y el mismo inicio de sesión.

## Inicio local en PowerShell

Usa la base `dermacare` creada con el esquema del proyecto, que incluye las tablas `usuario`, `paciente`, `dermatologo`, `servicio` y `cita`. Si tu conexión difiere de la local, configura `MYSQL_HOST`, `MYSQL_PORT`, `MYSQL_USER`, `MYSQL_PASSWORD` o `MYSQL_DB` según corresponda.

En MySQL Workbench, selecciona esa base y ejecuta [la migración del historial de indicaciones](database/001_tratamiento_indicacion_revision.sql), seguida de [la migración de consulta, fotografías y avisos](database/002_flujos_figma.sql). Puedes ejecutar ambas de nuevo sobre la misma base.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:DERMACARE_SECRET_KEY = & .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"
.\.venv\Scripts\python.exe -m flask --app app run
```

Abre <http://127.0.0.1:5000>. Los pacientes pueden registrarse desde `/register`.

Para crear una cuenta de administrador, ejecuta este comando en otra terminal. Flask solicitará nombre, correo y contraseña.

```powershell
.\.venv\Scripts\python.exe -m flask --app app crear-admin
```

Para habilitar las reservas, registra una clínica y sus horarios, crea un servicio y asigna a un dermatólogo con disponibilidad.

El dermatólogo usa el mismo inicio de sesión con la cuenta creada en administración. Desde su agenda puede registrar una consulta para una cita confirmada que ya haya comenzado. Después puede agregar diagnósticos, tratamientos y seguimientos.

Para guardar fotografías de hasta 5 MB, configura el servidor MySQL con un valor de `max_allowed_packet` de al menos 16 MB.

## Avisos por correo

El centro de avisos funciona con la base MySQL. Para enviar correos a quienes activaron esa opción, configura un servidor SMTP con TLS implícito mediante las variables DERMACARE_SMTP_HOST, DERMACARE_SMTP_PORT (465 por defecto) y DERMACARE_SMTP_FROM. Si el servidor pide autenticación, configura DERMACARE_SMTP_USER y DERMACARE_SMTP_PASSWORD.

Ejecuta este comando desde el entorno de la aplicación. Procesa hasta 100 avisos pendientes por ejecución y se puede programar para que se ejecute periódicamente.

~~~powershell
.\.venv\Scripts\python.exe -m flask --app app enviar-avisos
~~~
