# DermaCare · Panel administrativo

Proyecto Flask del panel de administración de la clínica dermatológica
**DermaCare**, conectado a MySQL (Laragon) y con los datos de las interfaces
(usuarios, pacientes, dermatólogos, servicios, citas, reportes y configuración).

## Requisitos

- Python 3.10+
- MySQL / MariaDB de Laragon iniciado
- Dependencias del archivo `requirements.txt`

```bash
pip install -r requirements.txt
```

## 1. Cargar la base de datos

El script crea la base `clinica_dermatologica` (si no existe), crea las tablas y
carga los datos que se muestran en las interfaces:

```bash
python seed_db.py
```

> Si tu MySQL usa otra contraseña o usuario, define las variables de entorno
> `MYSQL_HOST`, `MYSQL_USER`, `MYSQL_PASSWORD` y `MYSQL_DB` antes de ejecutar el
> script.

## 2. Ejecutar la aplicación

```bash
python app.py
```

Abre <http://127.0.0.1:5000>.

## Credenciales de prueba

| Rol           | Correo                        | Contraseña |
| ------------- | ----------------------------- | ---------- |
| Administrador | `sofia.vargas@dermacare.com`  | `admin123` |
| Dermatólogo   | `ana.torres@dermacare.com`    | `demo123`  |
| Paciente      | `maria.gonzalez@correo.com`   | `demo123`  |

## Rutas del panel

- `/administrador` — Dashboard con métricas reales desde MySQL
- `/administrador/usuarios` — Usuarios registrados
- `/administrador/pacientes` — Pacientes y su última cita
- `/administrador/dermatologos` — Equipo médico
- `/administrador/citas` — Agenda de citas
- `/administrador/servicios` — Catálogo de servicios
- `/administrador/reportes` — Indicadores calculados desde la base
- `/administrador/configuracion` — Datos de la clínica (editable)

## Conexión a la base de datos

La conexión se configura en `app.py` mediante `Flask-MySQLdb`:

```python
app.config["MYSQL_HOST"] = os.environ.get("MYSQL_HOST", "localhost")
app.config["MYSQL_USER"] = os.environ.get("MYSQL_USER", "root")
app.config["MYSQL_PASSWORD"] = os.environ.get("MYSQL_PASSWORD", "")
app.config["MYSQL_DB"] = os.environ.get("MYSQL_DB", "clinica_dermatologica")
```
