# DermaCare

## Cómo iniciar la app

Con MySQL encendido y la base creada, abre PowerShell en la carpeta del proyecto.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:DERMACARE_SECRET_KEY = & .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"
.\.venv\Scripts\python.exe -m flask --app app run
```

Abre [DermaCare](http://127.0.0.1:5000).

## Credenciales

- **MySQL local.** La app usa `localhost:3306`, usuario `root`, contraseña vacía y base `dermacare` por defecto. Si tu conexión usa otros datos, configura `MYSQL_HOST`, `MYSQL_PORT`, `MYSQL_USER`, `MYSQL_PASSWORD` o `MYSQL_DB` en PowerShell antes de iniciar.
- **Administrador.** Crea la cuenta desde PowerShell. El comando te pide nombre, apellidos, correo y contraseña.

  ```powershell
  .\.venv\Scripts\python.exe -m flask --app app crear-admin
  ```

- **Paciente.** Crea tu cuenta en [Registro](http://127.0.0.1:5000/register).
- **Dermatólogo.** Crea la cuenta desde la sección **Dermatólogos** del panel de administración.

## Cómo ejecutar la base de datos

1. Conéctate a MySQL 8.0.16 o posterior en MySQL Workbench con una cuenta con permisos `CREATE` y `REFERENCES` sobre la base.
2. Abre [database/dermacare.sql](database/dermacare.sql) desde **File → Open SQL Script** y ejecuta todo el archivo con el botón del rayo.
3. Actualiza **Schemas** y comprueba que `dermacare` tenga 21 tablas en una instalación nueva.

Puedes ejecutar el script de nuevo y conservar los datos existentes. Si el servidor ya te asignó una base, omite `CREATE DATABASE` y ajusta `USE dermacare` y `MYSQL_DB` al nombre asignado.

Para fotos de hasta 5 MB, pide al administrador de MySQL que configure `max_allowed_packet` en al menos 16 MB si el límite actual es menor.
