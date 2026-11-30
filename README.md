# HABITA

Plataforma web para documentar inspecciones de viviendas afectadas por un sismo, desarrollada para la Unidad de Gestión del Riesgo (UGR) de Cali.

**Prototipo académico.** Los registros no tienen validez oficial, no es un protocolo institucional de inspección y la aplicación no está preparada para producción.

Tecnología: Python 3.14, Django 5.2 LTS, PostgreSQL 18, plantillas de Django con HTMX y Tailwind CSS (el CSS ya está compilado), Pillow para validar fotos y ffprobe para validar videos.

## 1. Requisitos (Windows)

| Herramienta | Versión | Para qué |
| --- | --- | --- |
| Python | 3.14 | La aplicación, siempre en un entorno virtual |
| PostgreSQL | 18 | Base de datos; `pg_dump` y `pg_restore` se usan para las copias de seguridad |
| FFmpeg (solo `ffprobe`) | 9.1, paquete «release essentials» de Gyan.dev | Validar videos. Sin él las fotos funcionan y los videos se rechazan |

Descarga FFmpeg solo de su publicación oficial, comprueba su SHA-256 publicado y extráelo fuera de la carpeta del proyecto. No hace falta añadirlo al `PATH`.

Todos los comandos son de PowerShell y se ejecutan desde la carpeta del proyecto.

## 2. Base de datos PostgreSQL

Con `psql` como superusuario de PostgreSQL, crea un rol **sin** privilegios de superusuario y su base de datos. El permiso `CREATEDB` solo lo necesita `verify_backup`, que restaura las copias en una base temporal:

```sql
CREATE ROLE habita_dev LOGIN CREATEDB PASSWORD 'una-contraseña-larga';
CREATE DATABASE habita_db OWNER habita_dev;
```

## 3. Variables de entorno

La aplicación no lee archivos `.env`: las variables se definen en Windows, a nivel de usuario. La lista completa, con valores de ejemplo, está en [`.env.example`](.env.example).

```powershell
[Environment]::SetEnvironmentVariable('HABITA_DB_PASSWORD', 'una-contraseña-larga', 'User')                        # obligatoria
[Environment]::SetEnvironmentVariable('HABITA_FFPROBE_PATH', 'C:\ruta\ffmpeg-9.1-essentials\bin\ffprobe.exe', 'User')  # videos
[Environment]::SetEnvironmentVariable('HABITA_PG_BIN_DIR', 'C:\Program Files\PostgreSQL\18\bin', 'User')            # copias de seguridad
```

Abre una terminal nueva para que se apliquen. Las demás variables son opcionales en desarrollo:

| Variable | Valor por defecto |
| --- | --- |
| `HABITA_DB_NAME`, `HABITA_DB_USER`, `HABITA_DB_HOST`, `HABITA_DB_PORT` | `habita_db`, `habita_dev`, `localhost`, `5432` |
| `HABITA_EVIDENCE_ROOT` | `%LOCALAPPDATA%\Habita\evidence\development` |
| `HABITA_BACKUP_ROOT` | `%LOCALAPPDATA%\HabitaBackups` |

Nunca guardes contraseñas en archivos del proyecto.

## 4. Instalación

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements\base.txt -c requirements\lock.txt
.\.venv\Scripts\python.exe manage.py migrate
```

`requirements\base.txt` contiene las dependencias directas y `requirements\lock.txt` fija también las indirectas en las versiones verificadas.

Hasta que inicialices la raíz de evidencias (sección 5), las órdenes de gestión muestran el aviso `inspections.W006`; es lo esperado.

## 5. Raíz privada de evidencias

Las fotos y videos se guardan fuera de la carpeta del proyecto, en una carpeta que la aplicación nunca crea por sí sola y que no se publica en la web:

```powershell
.\.venv\Scripts\python.exe manage.py init_evidence_root
.\.venv\Scripts\python.exe manage.py check        # ya sin el aviso inspections.W006
```

## 6. Primera cuenta y arranque

Para empezar sin datos, crea una cuenta de administración:

```powershell
.\.venv\Scripts\python.exe manage.py createsuperuser
```

La orden pide usuario, correo (opcional), documento institucional, nombres, apellidos y contraseña. La cuenta debe cambiar su contraseña en el primer acceso y no tiene habilitación técnica para emitir dictámenes.

Arranca el servidor de desarrollo:

```powershell
.\.venv\Scripts\python.exe manage.py runserver
```

Abre <http://127.0.0.1:8000/> e inicia sesión. La administración de cuentas está en `/admin/`.

## 7. Datos de demostración (opcional)

La orden `seed_demo` crea cuentas e inspecciones ficticias, marcadas `[DEMO]`, con fotos sintéticas. Solo funciona con la configuración de desarrollo, y se niega a ejecutarse si existe alguna cuenta que no sea de demostración (incluida la creada con `createsuperuser`), para no mezclar datos ficticios con reales. Úsala en una base recién creada, antes de crear cuentas propias.

La contraseña de las cuentas de demostración sale de una variable y nunca se muestra:

```powershell
$env:HABITA_DEMO_DATA_ENABLED = 'true'
$env:HABITA_DEMO_PASSWORD = 'elige-una-contraseña-larga'
.\.venv\Scripts\python.exe manage.py seed_demo
```

| Cuenta | Perfil |
| --- | --- |
| `demo.inspectora` | Inspectora con habilitación técnica: inspecciones presentadas y borradores |
| `demo.inspector` | Inspector sin habilitación: solo lectura de sus inspecciones |
| `demo.consultora` | Administradora con el permiso de consulta administrativa |
| `demo.plataforma` | Superusuario: administración de cuentas, sin consulta |

Si la orden falla a medias, informa de que los datos están incompletos y no los completa ni los borra. Para recuperarse hay que restaurar una copia previa o recrear la base, así que conviene hacer una copia (sección 9) antes de ejecutarla.

## 8. Uso por perfil

- **Inspector habilitado**: «Nueva inspección» abre un formulario de seis pasos: vivienda, elementos, evidencias, seguro, habitabilidad y revisión. Se guarda en cada paso y se reanuda desde «Inspecciones». Lo presentado ya no se puede modificar.
- **Inspector sin habilitación**: ve sus inspecciones en solo lectura.
- **Consultor administrativo**: «Consulta» muestra un panel y todas las inspecciones presentadas, con filtros. Cada consulta de una inspección ajena queda auditada. Nunca ve borradores ajenos ni puede editar.
- **Administración** (`/admin/`): cuentas, roles, permisos y registro de auditoría.

Evidencias admitidas:

- **Fotos**: JPEG, PNG o WebP, de hasta 20 MiB.
- **Videos**: MP4 o MOV con video H.264 y audio AAC-LC, de hasta 60 segundos, 1920×1080 y 50 MiB.

## 9. Copias de seguridad y mantenimiento

```powershell
.\.venv\Scripts\python.exe manage.py backup_data
.\.venv\Scripts\python.exe manage.py verify_backup "$env:LOCALAPPDATA\HabitaBackups\habita-backup-AAAAMMDD-HHMMSS"
.\.venv\Scripts\python.exe manage.py reconcile_evidence
```

- `backup_data` crea en `HABITA_BACKUP_ROOT` un directorio con:
  - el volcado de la base de datos;
  - las evidencias referenciadas;
  - un manifiesto con sus SHA-256.
- `verify_backup` comprueba las sumas, restaura la copia en una base y una carpeta temporales y las borra después. Nunca toca la base ni la raíz configuradas.
- `reconcile_evidence` es un diagnóstico de solo lectura que compara las filas de la base con los archivos guardados. Un «posible huérfano» no es seguro de borrar solo por aparecer en el informe.
- Las copias contienen los datos que haya en la base y **no están cifradas**. Guárdalas fuera de la carpeta del proyecto.
- Restaurar una copia es un proceso manual y reemplaza datos. Hazlo siempre en una base y una raíz nuevas:
  1. `pg_restore` del archivo `database.dump` en una base nueva.
  2. `init_evidence_root` en una raíz nueva y copia dentro el contenido de la carpeta `evidence\` de la copia.
  3. Apunta `HABITA_DB_NAME` y `HABITA_EVIDENCE_ROOT` a la base y la raíz nuevas.
  4. Ejecuta `migrate --check` y `reconcile_evidence`.

## 10. Antes de cualquier despliegue

Esta distribución no incluye la configuración de un servidor web. Antes de desplegar:

- Define `DJANGO_SETTINGS_MODULE=config.settings.production` y todas las variables de producción de `.env.example`: `HABITA_SECRET_KEY`, `HABITA_ALLOWED_HOSTS`, `HABITA_CSRF_TRUSTED_ORIGINS`, `HABITA_EVIDENCE_ROOT` y las de la base de datos.
- En producción, la comprobación de la raíz bloquea las órdenes de gestión hasta que la raíz exista, así que el orden es:
  1. `init_evidence_root`;
  2. `migrate`;
  3. `check --deploy`, que no debe mostrar incidencias.
- Sirve la aplicación con HTTPS y un servidor WSGI, y los archivos estáticos con `collectstatic`.
- Configura copias periódicas con `backup_data` y verifícalas con `verify_backup`.
- Nunca uses `seed_demo` ni mezcles datos de demostración con datos reales.

## 11. Limitaciones conocidas

- La aplicación se verificó en Edge y Chromium en Windows, y manualmente en Chrome para Android. Firefox y Safari no se han verificado.
- No se ha verificado con lectores de pantalla y los videos no tienen subtítulos.
- Las vistas previas de evidencias no se auditan una a una; las descargas sí.
- Las copias de seguridad no están cifradas.
- Quedan decisiones institucionales pendientes: habilitación de inspectores, retención de datos, metadatos de las fotos, firma, PDF, y revisión y enmienda de inspecciones.

## Origen de esta distribución

Esta distribución deriva de la versión académica aceptada `e4-complete` (commit `afdd93ae61cfc805d3c42e8b43252e65169c5fc4`). Contiene solo el código de la aplicación, sin pruebas automatizadas ni documentación interna de desarrollo.

- Los comentarios del código citan identificadores de especificaciones y decisiones de arquitectura (`SPEC-E*`, `ADR-*`, `E*-TA*`). Esos documentos se mantienen en el repositorio de ingeniería y no se incluyen aquí.
- [`MANIFEST.txt`](MANIFEST.txt) lista cada archivo con su SHA-256, salvo el propio manifiesto y los metadatos de Git.

## Verificación de la distribución (2026-11-30)

La distribución se instaló siguiendo este README en un entorno limpio: entorno virtual nuevo, base de datos PostgreSQL propia y raíz de evidencias independiente.

- **Instalación**: pip instaló exactamente las 7 dependencias fijadas y `migrate` aplicó las 31 migraciones. `check`, `makemigrations --check`, `migrate --check` y `check --deploy` (configuración de producción) terminaron sin incidencias.
- **Datos de demostración**: `seed_demo` creó datos completos.
- **Prueba funcional por HTTP**: 32 de 32 comprobaciones superadas.
  - Acceso con contraseña, rechazo de credenciales erróneas y de peticiones sin CSRF.
  - Inspección completa en seis pasos con foto y video, validados con Pillow y ffprobe.
  - Vista previa por rangos y descarga de las evidencias. Una inspección presentada ya no se puede editar.
  - Restricciones de los cuatro perfiles; las inspecciones y evidencias ajenas responden 404.
- **Mantenimiento**: `reconcile_evidence`, `backup_data` y `verify_backup` terminaron correctamente.

Las pruebas automatizadas completas (1749 superadas en la versión de origen) se ejecutan en el repositorio de ingeniería; esta distribución no las incluye.

## Licencia

HABITA no se distribuye con una licencia de código abierto. Los componentes de terceros incluidos conservan sus licencias: consulta [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
