# Gestor documental de nómina — versión 2

## Flujo operativo

1. **Inicio:** indicadores filtrables por empresa, ejercicio y semana. El porcentaje de cumplimiento es `PDF disponibles firmados / todos los PDF disponibles`; incluye los históricos sin verificar en el denominador. Si no hay PDF, el porcentaje no se calcula. Los recibos faltantes son empleados del padrón explícitamente confirmado sin PDF disponible en el catálogo. No se infiere el padrón a partir de empleados actualmente activos. Para saber si un faltante realmente no existe en SharePoint, comprueba la fecha y cobertura de la sincronización y revisa las incidencias.
2. **Sincronizar históricos:** recorre, solo con lecturas de Graph y paginación, la estructura configurada `raíz/empresa/NÚMERO - NOMBRE/año/PDF`. Los históricos reconocidos se insertan como **Sin verificar**. Conserva las confirmaciones existentes, recupera referencias y carpetas web y descubre empleados históricos aun si no están en el JSON actual. No deduce si están activos. Es idempotente por `drive_id + item_id`; si un documento cambia de identidad, bloquea su disponibilidad y genera una incidencia en vez de transferir la firma a otro periodo o empleado. Si un documento ya no se encuentra en una empresa recorrida, se marca no disponible sin eliminar su historial. Si la empresa no pudo identificarse, se informa una incidencia y se conservan sus referencias previas. Un fallo de Graph en mitad del recorrido no aplica una sincronización parcial. `MAX_SYNC_ITEMS` limita el recorrido. El trabajo va por la misma cola que las importaciones. No crea ni modifica nada en SharePoint. Los documentos con nombres o estructuras no reconocidos no se clasifican automáticamente: aparecen en Incidencias. La primera sincronización puede tardar según la cantidad de carpetas y archivos.
3. **Importar recibos:** el distribuidor existente se conserva. La simulación nunca escribe documentos ni registros de firma/catálogo (sí mantiene su reporte). Las nuevas cargas confirmadas se incorporan como **Pendiente de firma**, y los documentos ya existentes se incorporan como **Sin verificar** si aún no estaban indexados. Repetir una importación o sincronización no cambia firmas previamente confirmadas. Si no se recupera metadata web tras una carga confirmada, se conserva el ID y el reporte advierte que debe sincronizarse. Los archivos con bytes idénticos en el ZIP se deduplican usando la prioridad existente; dos PDF válidos con contenido distinto para un mismo periodo se envían a revisión. Nunca se sustituye un archivo remoto. Cuando ya existe un periodo con otro nombre, se conserva la protección y se genera una incidencia para determinar si es otro formato, extraordinario o sustitución. El sistema no selecciona un documento entre comprobantes distintos. Para archivar una nómina extraordinaria real, revisa y archiva el PDF con un nombre reconocido en SharePoint mediante el procedimiento autorizado, después sincroniza. Cada PDF podrá verse y confirmarse individualmente. No se automatiza una sustitución fiscal.
4. **Empleados:** consulta por empresa, estado laboral, nombre o número; identidad compuesta `empresa + número` (ceros iniciales preservados). El JSON sigue siendo la fuente de nombres y estado laboral de los empleados configurados. Puedes añadir `"estatus_laboral":"Activo"` o `"estatus_laboral":"Baja"` junto al nombre. Si no existe ese dato, se muestra **No informado**. Si un empleado desaparece del JSON no se infiere baja; se conserva su historial. Los empleados descubiertos en SharePoint no se habilitan automáticamente para nuevas importaciones: agrega el registro válido a la configuración si corresponde. El historial individual muestra ejercicio/semana, archivo, estado y registro de firma, incluso referencias que ya no están disponibles. Los botones abren la carpeta o el PDF en SharePoint; la descarga autenticada se hace desde el gestor y valida que el documento siga dentro del árbol configurado. No se crean enlaces públicos; el enlace de edición sigue sujeto a los permisos Microsoft del usuario.
5. **Control de firmas:** selecciona empresa, año y semana. Pega el padrón real (uno o varios números por línea, separados por espacio, coma o punto y coma) y confirma. Si no existe padrón, el sistema no calcula los faltantes. Los estados de documento son Pendiente de firma, Firmado o Sin verificar; Sin recibo es un estado derivado del padrón, no un documento ficticio. Los periodos con más de un comprobante muestran todos los PDF y una advertencia. Abre el PDF correcto desde SharePoint, firma con stylus en la Surface, guarda en SharePoint, verifica que el documento guardado contiene la firma y confirma en el gestor. La confirmación registra fecha/hora UTC, identificador y nombre del operador; corregir requiere motivo. Cada cambio conserva estado anterior y nuevo. La interfaz no edita PDF ni considera una modificación de SharePoint como prueba de firma. Es necesario validar en la Surface real el flujo de edición/guardado del visor utilizado; si no puede guardar sobre SharePoint, RH deberá usar el procedimiento autorizado alternativo y verificar la versión guardada antes de confirmar.
6. **Historial de operaciones e Incidencias:** consulta trabajos con paginación y reportes JSON, además del registro persistente de firma, padrón, descargas, sincronización, revisión y resúmenes/errores de importación. El cierre de una incidencia requiere nota y no modifica el archivo ni acredita firma. Las incidencias repetidas se agrupan por evidencia; un cambio de evidencia puede crear otra incidencia. Una incidencia resuelta sigue en el historial y su fecha de última detección se actualiza si reaparece. Un mismo periodo con múltiples PDF siempre mantiene su aviso visual independientemente de haber cerrado la incidencia.

## Persistencia y futura integración ERP

El volumen original `payroll_data:/data` sigue siendo el único volumen de datos. Al arrancar se amplía de forma aditiva `jobs.sqlite3` (trabajos, bloqueos y actor/tipo) y se crea `catalog.sqlite3`, independiente de la retención de reportes. No se borran las tablas anteriores. Tablas persistentes: `employees`, `receipts`, `periods`, `expected_employees`, `signature_history`, `audit`, `review_issues`, `sync_runs`. En modo Entra se crea además `auth.sqlite3` para sesiones y flujos temporales; no se guardan los tokens OAuth en el navegador ni en el catálogo. Los trabajos de la versión anterior se identifican como importaciones con actor desconocido. No se inventan confirmaciones pasadas; sincroniza y verifica los históricos. Los reportes completos siguen sujetos a `REPORT_RETENTION_DAYS` y el registro de auditoría conserva el resumen y las incidencias independientemente de ese plazo. Define retención, acceso y cifrado con la organización.

Cada registro documental expone `id`, `company`, `employee`, `year`, `week`, `filename`, `drive_id`, `item_id`, `web_url`, `folder_url`, `signature`, `available`, `archived_at`, `indexed_at`, `last_seen`, `signed_at`, `signed_by`, `signed_name`. El par `drive_id,item_id` identifica el documento real. La API permite futuras consultas desde el ERP, pero no conecta ni escribe todavía en `erp_compensacion_nominas_empleado`. No se incluye conciliación fiscal, timbrado, OCR, editor PDF propio ni firma electrónica avanzada. No hay soporte para reutilización de un número de empleado por otra persona dentro de una misma razón social sin revisar y corregir previamente la identidad.

## API (prefijo `/api/v1`)

| Método | Recurso | Función |
|---|---|---|
| GET | `/meta`, `/dashboard` | Empresas/configuración e indicadores |
| GET | `/employees`, `/receipts` | Directorio e historial paginados |
| GET | `/receipts/{id}/history` | Registro de firma |
| GET | `/receipts/{id}/download` | Descarga privada del documento |
| PATCH | `/receipts/{id}/signature` | `state`, `expected_state`, `note`, `confirm_saved` |
| GET / PUT | `/periods/{company}/{year}/{week}/roster` | Padrón; PUT: `{"employees":["296"]}` |
| GET | `/missing` | Faltantes del padrón confirmado |
| POST | `/sync` | Encolar sincronización de lectura |
| GET | `/jobs`, `/jobs/{id}`, `/jobs/{id}/report` | Trabajos, estado y reportes |
| POST | `/payroll/preview`, `/payroll/upload` | Distribuidor original |
| GET | `/review`, `/audit` | Incidencias y auditoría |
| POST | `/review/{id}/resolve` | Cerrar incidencia con `{"note":"..."}` |

Filtros de indicadores/recibos: `company`, `year`, `week`; historial individual: `company` y `employee`; directorio: `company`, `employment`, `search`; listados: `limit` y `offset` (máximo 500 por consulta). El estado esperado evita pisar un cambio concurrente. Los datos JSON conservan los códigos de empresa y empleado como strings. El modo clave conserva compatibilidad con API Bearer previa. En modo Entra, las peticiones de la interfaz usan cookie segura y `X-Payroll-Request: 1` para las operaciones de escritura; la clave compartida deja de autorizar. `/auth/me` devuelve identidad y rol. No se publica CORS abierto.

## Autenticación individual Microsoft Entra ID

La aplicación de Graph existente (credencial de servicio, acceso al sitio de nómina) se conserva. Para operadores humanos crea **otro registro de aplicación** en el mismo tenant, de tipo single-tenant. No otorgues permisos Graph de aplicación a la aplicación de login. Los roles autorizan el gestor y no cambian permisos de SharePoint del usuario.

1. En Microsoft Entra, registra una app `Payroll UI`, de cuentas solo de tu organización.
2. En Authentication, agrega plataforma **Web** y la URI de redirección exacta `https://<nombre-interno>/auth/callback` (requiere DNS/certificado real). No habilites implicit grant. El backend usa authorization code con PKCE y valida firma, audiencia, issuer, tenant, nonce, expiración y roles del ID token.
3. Crea un secreto para la app UI, guarda únicamente su VALUE en `.env`, distinto del secreto/certificado Graph. Configura rotación de credenciales.
4. En App roles define roles permitidos para usuarios/grupos con valores exactos: `Payroll.Systems`, `Payroll.HR`, `Payroll.Read`. En Enterprise applications de la app UI, activa **Assignment required** y asigna usuarios/grupos autorizados. El rol de consulta no puede importar, sincronizar, editar padrón, confirmar firma ni resolver incidencias. Sistemas y RH pueden realizar la operación del gestor; la configuración técnica del servicio sigue bajo control de Sistemas en Debian. Todos los roles ven las razones sociales configuradas; no se ha implementado autorización por empresa. Asigna solo a quienes tengan permiso de consulta de nóminas de todas ellas.
5. En `.env` local configura:

```dotenv
AUTH_MODE=entra
ENTRA_UI_CLIENT_ID=<guid-de-la-app-ui>
ENTRA_UI_CLIENT_SECRET=<valor-del-secreto-ui>
APP_PUBLIC_URL=https://<nombre-interno>
SESSION_HOURS=8
APP_BIND=127.0.0.1
APP_PORT=8090
```

Mantén `AZURE_TENANT_ID`, `AZURE_CLIENT_ID` y sus credenciales Graph existentes. `APP_PUBLIC_URL` debe ser el origen HTTPS sin ruta ni slash final. Configura el proxy y el DNS con `DEPLOY.md`. El login usa cookies `Secure`, `HttpOnly`, `SameSite=Lax` con estado y nonce de un solo uso, y guarda el identificador de operador (`tenant:oid`). La sesión local vence como máximo con el ID token (o el límite `SESSION_HOURS`), y el logout cierra la sesión de la aplicación; no cierra todas las aplicaciones de Microsoft. Cambios de roles en Entra se reflejan al volver a iniciar sesión, por lo que para revocación urgente también debes invalidar las sesiones locales conforme al procedimiento de Sistemas. La base de sesiones se puede vaciar con el servicio detenido y tras asegurar su ubicación; no borres las otras bases. El modo `AUTH_MODE=key` registra explícitamente `shared-api-key` y es solo para pruebas, no para auditoría individual productiva.

## Validación previa a producción

- Revisa el `git diff`, la configuración real, el volumen y el espacio libre; deja `DRY_RUN=true` y usa un sitio/padrón de pruebas.
- Verifica conexión Graph, sincronización (repetida y sin escritura remota), nombres históricos, links, descargas y errores/revisión. Comprueba que la sincronización no transfiere firmas ni duplica registros.
- Confirma que un ZIP con dos PDFs distintos del mismo periodo no carga ninguno; que un ZIP repetido no sobrescribe documentos; que no se crean archivos en simulación.
- Prueba ambos roles operativos y un rol solo lectura, una cuenta no autorizada, caducidad de sesión y logout. Prueba que un usuario sin acceso a SharePoint no pueda abrir/editarlos en SharePoint; el acceso al catálogo y a descargas se otorga por el rol Payroll.
- Verifica la firma manual, la conservación de la versión de SharePoint, confirmación individual y corrección con motivo. Recrea el contenedor y confirma persistencia de los estados.
- Establece política de retención/respaldos, cifrado del servidor y permisos de mínimo privilegio, revisa vulnerabilidades de dependencias y limita el acceso. Desactiva DRY_RUN únicamente después de aprobar las pruebas con RH y Sistemas.

Pruebas automatizadas locales: `python -m pytest -q`. Se han probado las rutas principales con Graph simulado, documentos ficticios y SQLite temporal. No se ha ejecutado el contenedor ni conectado al tenant real; las pruebas de Entra son de flujo/validación de token simulado. La interfaz se comprobó en Chromium con el backend local a través de un puente de pruebas (sin navegar a un servidor externo). No constituye validación de edición en Surface ni auditoría de seguridad.
