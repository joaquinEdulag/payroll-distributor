# Payroll Distributor | Edulag, Pentágono y Tequilera

Gestor documental de RH v2: distribuye recibos semanales PDF, sincroniza históricos de SharePoint Online y controla firmas manuales por periodo. Python 3.13, FastAPI, Docker Compose, Microsoft Graph, SQLite. El servicio se ejecuta en Docker y no depende del ERP. Consulta [DEPLOY.md](DEPLOY.md) para versionado GitHub y despliegue automático, y [GESTOR_RH.md](GESTOR_RH.md) para las nuevas funciones y Entra ID.

## 1. Antes de levantar el servicio

Necesitas Docker Engine y Docker Compose v2 funcionando en Debian, salida HTTPS a `login.microsoftonline.com`, `graph.microsoft.com` y los hosts de carga de Microsoft, reloj sincronizado (NTP), un sitio y una biblioteca de SharePoint Online, y un administrador de Microsoft 365 que pueda registrar/autorizar la aplicación. El servicio trabaja en la nube pública de Microsoft; no admite SharePoint Server local ni otras nubes sin adaptación.

Documentación de instalación de Docker en Debian: https://docs.docker.com/engine/install/debian/

La carpeta raíz en la biblioteca debe existir. Con los valores de fábrica deben existir también `edu`, `pent`, `teq` dentro de `Recibos de Nominas`. No crees manualmente carpetas de empleado o año: el servicio lo hará. Si necesitas que cree las tres carpetas de empresa, usa `CREATE_COMPANY_FOLDER=true` después de comprobar la raíz.

Extrae el ZIP y entra a `payroll-distributor/`. Copia la configuración y protege el archivo:

```bash
cp .env.example .env
chmod 600 .env
openssl rand -hex 32
```

Copia el resultado de `openssl rand` a `API_KEY` dentro de `.env`. Esta es una credencial **del servicio**, distinta de la credencial de Microsoft. No uses el valor de ejemplo ni la envíes por correo o chat.

## 2. Obtener los parámetros de Microsoft, paso por paso

### 2.1 Registrar la aplicación en Entra ID

1. Entra en https://entra.microsoft.com con una cuenta de la organización autorizada para registrar aplicaciones.
2. **Entra ID > App registrations (Registros de aplicaciones) > New registration (Nuevo registro)**.
3. Nombre: `Payroll Distributor`. Tipo de cuenta: cuentas únicamente de este directorio organizativo (single tenant). No agregues URI de redirección para este servicio sin sesión de usuario.
4. Selecciona **Register**. En **Overview / Información general**, copia **Directory (tenant) ID** a `AZURE_TENANT_ID` y **Application (client) ID** a `AZURE_CLIENT_ID`. No uses el Object ID.

Referencia: https://learn.microsoft.com/entra/identity-platform/howto-create-service-principal-portal

### 2.2 Credencial de aplicación: certificado recomendado o secreto

**A. Certificado (recomendado para producción):** en la carpeta del proyecto, crea una clave RSA y un certificado público. Los comandos solicitan `openssl` en Debian; solo sube a Entra el archivo público `.crt`.

```bash
mkdir -p certs
umask 077
openssl req -x509 -newkey rsa:3072 -sha256 -nodes -days 365 \
  -keyout certs/payroll.key -out certs/payroll.crt \
  -subj '/CN=Payroll Distributor'
```

En el registro de aplicación: **Certificates & secrets > Certificates > Upload certificate**, selecciona `certs/payroll.crt` y agrega. Conserva la clave privada exclusivamente en el servidor. Configura:

```dotenv
AZURE_CLIENT_SECRET=
AZURE_CERT_PATH=/app/certs/payroll.crt
AZURE_KEY_PATH=/app/certs/payroll.key
```

El contenedor corre como UID/GID 10001, no como root. Asegura permisos de lectura mínimos para ese grupo:

```bash
sudo chgrp 10001 certs certs/payroll.crt certs/payroll.key
chmod 750 certs
chmod 640 certs/payroll.crt certs/payroll.key
```

El código usa una aserción JWT PS256 de vida corta, firmada con la clave RSA, y obtiene el token mediante client credentials. Registra la fecha de expiración y rota el certificado antes de vencer: agrega uno nuevo en Entra, actualiza los archivos, recrea el servicio y comprueba la conexión antes de retirar el anterior.

**B. Secreto (alternativa de puesta en marcha):** **Certificates & secrets > Client secrets > New client secret**. Elige una caducidad corta y guarda inmediatamente el **Value** (valor), no el **Secret ID**. En `.env`, usa comillas simples si contiene caracteres interpretados por Compose.

```dotenv
AZURE_CLIENT_SECRET='VALOR_DEL_SECRETO'
AZURE_CERT_PATH=
AZURE_KEY_PATH=
```

Configura solo una opción. Microsoft recomienda certificados o credenciales federadas sobre secretos en producción. La aplicación implementa certificado y secreto, no identidad federada. No publiques `.env`, la clave privada ni el catálogo real en Git o sistemas de tickets.

Referencias: https://learn.microsoft.com/entra/identity-platform/how-to-add-credentials y https://learn.microsoft.com/entra/identity-platform/certificate-credentials

### 2.3 Permiso de la aplicación de nóminas

En el registro `Payroll Distributor`, entra en **API permissions > Add a permission > Microsoft Graph > Application permissions (Permisos de aplicación)**. Busca `Sites.Selected`, agrégalo y pide a un administrador autorizado que haga **Grant admin consent for [organización]**. Verifica el consentimiento concedido. No añadas `Sites.ReadWrite.All`, `Files.ReadWrite.All` ni `Sites.FullControl.All` a la app de nóminas. Si se agregó `User.Read` delegado por defecto y no se utiliza, se puede quitar.

`Sites.Selected` por sí solo no da acceso a ningún sitio. Falta la asignación explícita de `write` en el siguiente paso. La concesión `write` permite escribir y modificar recursos en ese sitio, aunque el código no implementa borrado ni reemplazo de recibos. Si hay otros datos confidenciales en el mismo sitio, es preferible un sitio dedicado a nóminas; este proyecto no implementa concesiones granulares a una biblioteca concreta.

### 2.4 Identificar el sitio y dar acceso de escritura

Desde SharePoint, abre el sitio que contiene la biblioteca. Usa la URL base del sitio, p. ej. `https://EMPRESA.sharepoint.com/sites/RRHH`. No uses un enlace compartido, la URL a un archivo ni `.../Forms/AllItems.aspx?id=...`. Para sitios con `/teams/` usa esa ruta real.

Un administrador debe realizar las operaciones siguientes usando **Microsoft Graph Explorer** (https://developer.microsoft.com/graph/graph-explorer) u otra herramienta administrativa. Inicia sesión en el mismo tenant. En Graph Explorer, en **Modify permissions**, concede el permiso **delegado** `Sites.FullControl.All` a Graph Explorer según las políticas de tu organización. El operador debe ser administrador de SharePoint o superior y miembro del sitio objetivo. Si las políticas no permiten Graph Explorer, pide al administrador usar una herramienta administrativa aprobada con permiso `Sites.FullControl.All`. **No concedas ese permiso al registro Payroll Distributor.**

**GET** para obtener el site ID:

```http
GET https://graph.microsoft.com/v1.0/sites/EMPRESA.sharepoint.com:/sites/RRHH
```

Para el sitio raíz de la organización: `GET https://graph.microsoft.com/v1.0/sites/EMPRESA.sharepoint.com`. Para `/teams/RRHH`, ajusta la ruta. Copia el campo `id` de la respuesta (habitualmente hostname y dos GUID separados por comas). Ejemplo ficticio:

```json
{"id":"EMPRESA.sharepoint.com,11111111-1111-1111-1111-111111111111,22222222-2222-2222-2222-222222222222"}
```

**POST** para asignar escritura a la aplicación de nóminas (no a Graph Explorer):

```http
POST https://graph.microsoft.com/v1.0/sites/SITE_ID_COMPLETO/permissions
Content-Type: application/json
```

Cuerpo JSON (reemplaza el ID por `AZURE_CLIENT_ID`):

```json
{
  "roles": ["write"],
  "grantedToIdentities": [
    {"application": {"id": "CLIENT_ID_DE_PAYROLL_DISTRIBUTOR", "displayName": "Payroll Distributor"}}
  ]
}
```

Debe responder HTTP `201 Created`. Para comprobar, con la herramienta administrativa:

```http
GET https://graph.microsoft.com/v1.0/sites/SITE_ID_COMPLETO/permissions
```

Busca el client ID y el rol `write`. Guarda el ID del permiso para eventual revocación. Si ya existe la concesión, verifica antes de crear otra. No necesitas una contraseña de usuario de Microsoft ni mantener Graph Explorer abierto para que funcione el servicio.

Referencias: https://learn.microsoft.com/graph/api/site-getbypath y https://learn.microsoft.com/graph/api/site-post-permissions y https://learn.microsoft.com/graph/permissions-selected-overview

### 2.5 Identificar la biblioteca de documentos (Drive ID)

En Graph Explorer, utilizando los permisos administrativos correspondientes:

```http
GET https://graph.microsoft.com/v1.0/sites/SITE_ID_COMPLETO/drives
```

Busca el objeto de la biblioteca que contiene `Recibos de Nominas`. Copia su `id` (puede comenzar con `b!`) a `SHAREPOINT_DRIVE_ID`; no copies el GUID de una lista ni el ID de una carpeta. El nombre puede ser `Documentos`, `Documents` u otro nombre personalizado. Copia el valor de `name` a `SHAREPOINT_LIBRARY_NAME`.

Puedes consultar su raíz con `GET https://graph.microsoft.com/v1.0/drives/DRIVE_ID/root/children`. Verifica que la ruta indicada en `SHAREPOINT_ROOT_PATH` corresponda a la ubicación real dentro de la biblioteca. Si la carpeta está anidada, usa por ejemplo `Recursos Humanos/Recibos de Nominas`. No incluyas el nombre de biblioteca, ni la URL, ni `Shared Documents` salvo que sea una carpeta real dentro de la biblioteca.

Referencia: https://learn.microsoft.com/graph/api/drive-list

El servicio puede resolver los identificadores usando `SHAREPOINT_SITE_URL` y el nombre exacto de biblioteca. Si se proporcionan los ID, prevalecen sobre las alternativas y el servicio comprueba que la biblioteca pertenece al sitio. Recomendamos fijar ambos ID cuando ya se conozcan para evitar ambigüedades.

## 3. Completar `.env` y el catálogo

Ejemplo **ficticio** de parámetros que debes completar (no reemplaces el `.env` completo con este fragmento):

```dotenv
API_KEY=CLAVE_ALEATORIA_DE_64_CARACTERES
AZURE_TENANT_ID=GUID_DEL_TENANT
AZURE_CLIENT_ID=GUID_DE_LA_APP
AZURE_CLIENT_SECRET=
AZURE_CERT_PATH=/app/certs/payroll.crt
AZURE_KEY_PATH=/app/certs/payroll.key
SHAREPOINT_SITE_URL=https://EMPRESA.sharepoint.com/sites/RRHH
SHAREPOINT_SITE_ID=
SHAREPOINT_DRIVE_ID=
SHAREPOINT_LIBRARY_NAME=Documentos
SHAREPOINT_ROOT_PATH='Recibos de Nominas'
DRY_RUN=true
```

Los valores `COMPANIES_JSON` y `config/patterns.json` ya incluyen tus tres empresas y las dos nomenclaturas proporcionadas. No es necesario editarlos si no cambian las reglas. Crea o conserva tu `config/employees.json` local, que se excluye del repositorio y del ZIP por privacidad. `config/employees.example.json` enseña la estructura con datos ficticios; no lo uses como catálogo real.

```json
{
  "1137": {"001": {"nombre": "Nombre real de empleado de Pentagono"}},
  "5106": {"001": {"nombre": "Nombre real de empleado de Tequilera"}},
  "8100": {"296": {"nombre": "Nombre real de empleado de Edulag"}}
}
```

Mantén números como cadenas, con ceros a la izquierda (`"001"`). La misma clave puede existir en distintas empresas. Incluye todos los empleados cuyo histórico se va a cargar, aun si ya no están activos. No inventes nombres ni utilices un catálogo desactualizado. Si se reutilizan números de empleado en una empresa, no proceses el histórico hasta resolver las identidades; este modelo no puede diferenciar dos personas con la misma clave de empresa y empleado.

```bash
sudo chgrp 10001 config config/employees.json config/patterns.json
chmod 750 config
chmod 640 config/employees.json config/patterns.json
```

Si no usas certificado, `certs/` puede estar vacío. Los JSON pueden suministrarse directamente mediante `EMPLOYEES_JSON` y `PAYROLL_PATTERNS_JSON` en `.env` (prevalecen sobre rutas de archivo). El catálogo real contiene datos personales: es preferible el archivo de solo lectura. Los cambios se cargan al arrancar: espera a que no haya trabajos pendientes, modifica la configuración y recrea el contenedor. No existe un endpoint público de recarga de catálogo.

## 4. Despliegue en Debian

Comprueba que Docker está instalado y que tu usuario tiene acceso autorizado al daemon (pertenecer al grupo docker equivale prácticamente a acceso root):

```bash
docker --version
docker compose version
# Desde el directorio del proyecto:
docker compose config --quiet
docker compose up -d --build
docker compose ps
docker compose logs --tail=100 payroll
```

Con `.env.example` nuevo, el servicio está publicado solo en `127.0.0.1:8090` del Debian; tu `.env` anterior prevalece. Para acceder desde tu PC por SSH (en una terminal local, no en el servidor):

```bash
ssh -N -L 8090:127.0.0.1:8090 usuario@IP_DEL_SERVIDOR
```

Abre http://127.0.0.1:8090 en el navegador de tu PC. El tráfico viaja por SSH. También está disponible `/docs` (Swagger). Para uso regular de RRHH desde una red interna, coloca un proxy HTTPS autenticado con los controles de acceso de la organización y el límite de carga correspondiente. No publiques el servicio mediante HTTP directo a internet ni cambies `APP_BIND` a `0.0.0.0` sin protegerlo.

La interfaz incorpora Inicio, Importar recibos, Empleados, Control de firmas, Historial e Incidencias. En `AUTH_MODE=key` solicita `API_KEY` solo para pruebas; la clave no identifica individualmente. En `AUTH_MODE=entra`, autentica operadores mediante una aplicación Entra separada, roles y cookie segura. Consulta [GESTOR_RH.md](GESTOR_RH.md).

## 5. Comprobación antes de permitir escritura

1. En la interfaz, inicia sesión y en **Importar recibos** pulsa **Verificar conexión**. Debe responder `status: ok`, con `site_id`, `drive_id`, `dry_run: true` y `check: read_only`. Esta operación verifica autenticación, lectura, sitio, biblioteca y raíz, no escritura.
2. Con `DRY_RUN=true`, selecciona un ZIP pequeño de prueba (idealmente un sitio o biblioteca de pruebas con datos ficticios). Pulsa **Simular carga**. El informe debe señalar `would_upload` para periodos nuevos, `duplicate_sharepoint` para existentes, `duplicate_zip` para repeticiones y `rejected` para desconocidos. Comprueba manualmente los destinos y carpetas previstas. No debe cambiar nada en SharePoint.
3. Tras validar con RRHH, cambia `DRY_RUN=false` en `.env` y recrea el contenedor: `docker compose up -d --force-recreate`. Mantén una copia del ZIP original bajo control de RRHH.
4. Realiza una carga de prueba con un único PDF válido y confirma que el archivo aparece en la empresa, empleado y año correctos. Vuelve a enviar el mismo ZIP, y luego un archivo con la otra nomenclatura del mismo periodo. Ambos deben omitirse. Revisa los permisos de los usuarios finales sobre el documento.

Si falla la verificación, revisa:

- `autenticacion_entra_fallida` (400/401): tenant/client correctos, valor del secreto y vencimiento, certificado público registrado, clave privada correspondiente, reloj del servidor.
- `graph_http_403`: consentimiento administrativo de **aplicación** y asignación explícita `write`; el sitio realmente es el concedido. Si la lectura funciona pero falla la carga, comprueba el rol y políticas/etiquetas de sensibilidad de la biblioteca.
- `graph_http_404`: ID o URL incorrecta, o recurso no visible para la aplicación.
- `biblioteca_no_encontrada_o_ambigua` o `carpeta_raiz_no_encontrada_o_ambigua`: corrige biblioteca y ruta raíz; no se crean automáticamente raíces erróneas.
- `carpeta_empresa_no_existe`: crea la carpeta exacta de empresa o habilita `CREATE_COMPANY_FOLDER=true`.
- `empleado_desconocido`: agrega el empleado real al catálogo correcto y recrea el servicio antes de reintentar.

## 6. Contrato de la API

Ejemplo base de pruebas `http://127.0.0.1:8090/api/v1` (adapta al puerto real). En modo clave todas las rutas API salvo `GET /health` requieren `Authorization: Bearer API_KEY`; en modo Entra se requiere sesión individual. Las nuevas rutas se documentan en [GESTOR_RH.md](GESTOR_RH.md). Los ZIP se reciben por `multipart/form-data` con el único campo `file`; el cliente debe enviar Content-Length. `POST` devuelve 202 y UUID, no el resultado inmediato. `DRY_RUN=true` impide escritura incluso usando `/upload`.

| Método | Ruta | Función |
|---|---|---|
| GET | `/health` | Salud del proceso/worker |
| GET | `/health/sharepoint` | Verificación de lectura de Graph |
| POST | `/payroll/preview` | Simulación siempre sin escritura |
| POST | `/payroll/upload` | Carga (simulada si DRY_RUN=true) |
| GET | `/jobs/{id}` | Estado y resumen |
| GET | `/jobs/{id}/report` | Informe completo al finalizar |

Ejemplo con `curl` (no escribas la clave directamente en el historial de comandos):

```bash
read -rsp 'API key: ' API_KEY; echo
curl -fsS -H "Authorization: Bearer $API_KEY" \
  http://127.0.0.1:8090/api/v1/health/sharepoint
curl -fsS -H "Authorization: Bearer $API_KEY" \
  -F 'file=@nominas.zip' http://127.0.0.1:8090/api/v1/payroll/preview
# Sustituye JOB_ID por el UUID devuelto:
curl -fsS -H "Authorization: Bearer $API_KEY" \
  http://127.0.0.1:8090/api/v1/jobs/JOB_ID/report
unset API_KEY
```

Estados de trabajo: `queued`, `running`, `completed`, `completed_with_errors`, `failed`. Resultados por archivo: `uploaded`, `would_upload`, `duplicate_sharepoint`, `duplicate_zip`, `rejected`, `error`, `ignored`, `review`. Los errores generales de ZIP, acceso o conexión pueden producir trabajo `failed` con una razón general y sin detalle de cada archivo. La previsualización es orientativa: la carga vuelve a consultar SharePoint, no reutiliza ciegamente el plan.

## 7. Reglas y estructura

- Firma: `RE_8100_Semanal_2026_10_296_FCA.pdf`; correo: `RE8100S2026-49-295-330.pdf`. Ambas expresiones son estrictas y extensibles; admiten mayúsculas/minúsculas y guion/guion bajo donde se han definido separadores. No buscan cualquier conjunto de números en cualquier archivo. No se interpreta el contenido del recibo ni se verifica que coincida con el nombre.
- Identidad: `(empresa, empleado, año, semana)`, con semana normalizada a entero 1–53. No se calcula el calendario ISO ni se infiere el año de una fecha; se confía en el periodo de nómina del nombre. La importación automática conserva la protección semanal ordinaria; varios comprobantes legítimos requieren revisión y pueden indexarse individualmente desde SharePoint.
- Recorre todas las entradas del ZIP incluidas en subcarpetas sin extraerlas al sistema de archivos. ZIP internos adicionales no se descomprimen. Rechaza rutas de escape, enlaces, ZIP cifrados, exceso de tamaño/ratio, PDF ilegible o cifrado. El análisis PDF es estructural y no constituye análisis antivirus, ni validación de firmas electrónicas ni CFDI. Solo operadores confiables deben subir documentos.
- Busca el empleado por prefijo exacto `NNN - ` dentro de su empresa. Si existe con otro nombre, reutiliza esa carpeta. Si hay dos coincidencias, rechaza. Crea carpeta de empleado y de año si faltan. No mueve, renombra ni elimina documentos remotos.
- Lista todos los archivos del año mediante paginación de Graph. Compara periodos sin importar sufijo o formato. Por defecto, un PDF existente no reconocible, una subcarpeta inesperada o un PDF mal clasificado bloquea el destino para evitar duplicados inadvertidos. Corrige la nomenclatura/configuración antes de desactivar `STRICT_EXISTING_PDFS`.
- En un ZIP con varias versiones válidas de un mismo periodo, se elige la prioridad más baja (firma por defecto) únicamente si el contenido es idéntico. Si difiere, el grupo se envía a revisión sin subir ninguno. Si el PDF de firma es inválido, se puede elegir la versión válida de correo. No sobrescribe, ni guarda ambos formatos. Los duplicados dentro del ZIP muestran qué archivo fue seleccionado.
- Conserva el nombre original (`PRESERVE_ORIGINAL_FILENAME=true`). Si se cambia a `false`, usa un nombre semanal canónico determinista compatible con los patrones de fábrica, reforzando la protección frente a cargas simultáneas con el mismo nombre. No renombra lo que ya está almacenado.
- Una única cola secuencial y un bloqueo `flock` en el volumen local evitan que dos trabajos del servicio escriban a la vez. Crea sesiones de carga Graph con política `fail`; cada PDF ocupa un solo fragmento (<60 MiB), limitado a 20 MiB por defecto. Nunca se usa la operación PUT de reemplazo de un archivo existente. Respeta Retry-After de Graph en los reintentos; si solicita esperar más de 300 s, reporta error en vez de reintentar demasiado pronto.
- SQLite registra un bloqueo de seguridad antes de iniciar una subida. Ante una respuesta incierta o caída, la siguiente carga revisa SharePoint: si encuentra el periodo lo omite y libera el bloqueo; si no, informa `periodo_pendiente_verificacion` en vez de arriesgar un duplicado. Si estás seguro de que no se guardó nada y no existe sesión de carga pendiente, puedes liberar manualmente el bloqueo (sección 8).
- El bloqueo funciona entre procesos que comparten el mismo volumen local; **no** constituye un bloqueo distribuido entre otros servidores o aplicaciones que escriban por su cuenta. No despliegues varias réplicas ni escribas simultáneamente por otros mecanismos en las carpetas de destino. El nombre canónico también ayuda, pero no evita una carga externa con un nombre diferente. SharePoint es la fuente remota de verdad.

Estructura resultante:

```text
Recibos de Nominas/
  edu/
    296 - Nombre real/
      2026/
        RE_8100_Semanal_2026_10_296_FCA.pdf
  pent/
    001 - Nombre real/
      2025/
        RE_1137_Semanal_2025_1_001_763.pdf
  teq/
    001 - Nombre real/
      2026/
        RE_5106_Semanal_2026_24_001_565.pdf
```

## 8. Operación, seguridad y mantenimiento

- `docker compose stop payroll` detiene sin borrar volumen. Un trabajo interrumpido vuelve a la cola cuando el worker arranca; se reevalúa completo, así que los periodos que ya se hayan guardado pueden figurar como duplicados. La propiedad `attempts` identifica reintentos.
- `docker compose up -d --force-recreate` aplica cambios de `.env`. Antes de cambiar catálogo/rutas/patrones, vacía la cola. No reutilices el volumen para otro destino SharePoint sin revisar bloqueos.
- El ZIP se guarda temporalmente en el volumen `payroll_data`, se elimina al finalizar y se conservan informes por `REPORT_RETENTION_DAYS` (30 por defecto). Los informes incluyen nombres de archivo, números de empleado y destinos; restringe el acceso al servidor, a las copias de seguridad y al volumen. El borrado lógico no es borrado seguro. Protege el almacenamiento con cifrado y políticas de retención de la organización. No uses `docker compose down -v`: eliminaría trabajos, bloqueos, reportes, catálogo y firmas.
- Los valores de fábrica permiten 5 trabajos pendientes de 500 MiB, más espacio temporal de recepción. Reserva espacio holgado en disco y establece límites del proxy/servidor. Configura alertas de disco, errores del contenedor y caducidad de credenciales. Limita los usuarios/redes que tienen acceso. Existe login Entra opcional para operadores, obligatorio para la operación productiva; no hay análisis de malware ni cifrado de volumen incorporados.
- No elimines registros de seguridad sin investigar. Para consultar periodos pendientes:

```bash
docker compose exec payroll python -m app.admin list-uncertain
```

Si hay una carga incierta, primero verifica manualmente el periodo y espera a que expire cualquier sesión de carga potencialmente pendiente. Si confirmas que no se almacenó el PDF y que no se puede completar una carga pendiente, detén el servicio y libera **solo** ese periodo. Ejemplo ficticio:

```bash
docker compose stop payroll
docker compose run --rm --no-deps payroll python -m app.admin release 8100:296:2026:10 --verified-absent
docker compose up -d
```

El comando no borra documentos de SharePoint. Reenvía el ZIP original para reintentar. Si el PDF sí existe, no liberes manualmente el bloqueo: una nueva ejecución lo reconocerá como existente.

## 9. Configuración avanzada y pruebas

Todos los parámetros de operación disponibles están documentados en `.env.example`. Las URLs de OAuth y Graph están fijadas a los hosts oficiales HTTPS de Microsoft (decisión de seguridad, no son datos particulares de tu tenant). Para introducir una nueva nomenclatura, agrega a `config/patterns.json` una expresión regular con grupos de captura Python `(?P<company>...)`, `(?P<year>...)`, `(?P<week>...)`, `(?P<employee>...)`. Las reglas se validan al arrancar y se rechazan si varias interpretaciones arrojan identidades distintas. Los patrones deben ser configurados por un administrador de confianza. No uses patrones indiscriminados que confundan empresa, año, semana y empleado.

Pruebas locales (opcional, no necesarias en el servidor Docker):

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest -q
```

Incluye pruebas de parser, catálogo, ZIP, prioridad, duplicados, rutas existentes, seguridad, credenciales de certificado, HTTP simulado de Graph, persistencia y API. Pruebas ejecutadas durante la preparación de v2: 42 satisfactorias. No se probó Docker Engine ni un tenant real en el entorno de generación. La primera carga real y la revisión de acceso, seguridad de dependencias y operación corresponden al despliegue de la organización. Las dependencias directas están fijadas a las versiones utilizadas en las pruebas locales; no hay un lockfile de dependencias transitivas ni una auditoría de vulnerabilidades.
