# Backfill mensual y recuperación

Desde `fide-Scraper/`, con Python 3.12 o superior y la misma `DATABASE_URL` del backend:

```bash
python -m scripts.run_import_history --since 2022-01 --country PAR --skip-completed
```

Cada mes confirma sus filas y checkpoint en una única transacción. Una interrupción conserva los
meses confirmados; el mes incompleto se revierte. Repetir el mismo comando retoma los pendientes.
Un error SQL o de descarga revierte solo ese mes y permite continuar los demás. El resultado contiene
`periods_imported`, `periods_failed`, `periods_not_published` y `periods_skipped`. La CLI devuelve código 1
si algún mes falló; los jobs de `/admin/import-history` también terminan en `failed`, conservando
el resultado parcial. Los checkpoints diarios no cuentan como snapshots mensuales completos.

`total_rows_parsed` y `rows_parsed` del checkpoint cuentan ahora los jugadores que pasan el prefiltro,
sumados entre modalidades. `total_records` cuenta upserts por modalidad, no jugadores únicos.
Los totales excluyen meses revertidos.

## Descargas y caché

- `FIDE_DOWNLOAD_DEADLINE_SEC=300`: plazo total de cada intento, cabeceras y cuerpo. La cancelación
  async interrumpe lecturas pendientes y elimina el parcial.
- `FIDE_DOWNLOAD_IDLE_TIMEOUT_SEC=120`: timeout de inactividad HTTP.
- `FIDE_DOWNLOAD_ATTEMPTS=3`: intentos por archivo; esperas de 1 y 2 segundos por defecto.
- Si el archivo mensual no devuelve el enlace estándar o falla HTTP, se reintenta tras 60/180/360 s.
  Agotados los reintentos, el mes falla sin checkpoint. Un HTML inesperado en lugar de un ZIP legado
  también es error; únicamente un 404 explícito del TXT legado representa una lista no publicada.
- `FIDE_HISTORY_PERIOD_PAUSE_SEC=20`: pausa al terminar cada mes antes del siguiente. Con workers,
  también se separan los inicios de solicitudes al archivo. Se puede usar 0 en pruebas locales.
- `EXPORT_PATH/cache/YYYY-MM-01/{standard,rapid,blitz}.zip`: ZIP históricos persistentes con metadatos
  de URL y tamaño, validados antes de reutilizarlos. Se verifica la estructura ZIP y la extracción
  comprueba CRC. Los parciales nunca se publican como caché. Con los tres ZIP disponibles se evita
  también la consulta a `a_download.php`. Las listas actuales siempre se descargan nuevamente.
- `--no-cache`: omite lectura, escritura y limpieza de caché.
- `FIDE_HISTORY_CACHE_MAX_AGE_DAYS=30` o `--cache-max-age-days N`: elimina archivos con fecha de
  descarga anterior a N días al iniciar la corrida. 0 conserva todo. Un proceso terminado con SIGKILL
  puede dejar un `.part`, que nunca se reutiliza y se elimina con esa misma limpieza.
- `--workers N`: de 1 (default) a 3 meses en paralelo, cada uno con su sesión; los errores son independientes.
  Comenzar con 1 para respetar el límite de solicitudes de FIDE.

Montar `EXPORT_PATH` en un volumen persistente al usar Docker. El prefiltro mantiene XML histórico como
fuente para conservar las columnas y partidas de cada modalidad. En XML sin namespaces examina los
bloques de jugador en bytes antes de crear árboles/dicts; conserva el parser general para namespaces.
En TXT calibra la columna Fed usando la primera fila válida: los encabezados antiguos pueden estar
centrados. Los IDs explícitos tienen prioridad; PAR y afiliados se combinan con OR.

## Reprocesar producción desde 2021

1. Pausar temporalmente los jobs diarios y mensuales durante el despliegue y el reproceso.
2. Aplicar Flyway V49 (partidas) y V54 (`normalize_fide_history_month`) del backend, y desplegar la nueva
   imagen del scraper. `postgresql://` se normaliza a `postgresql+psycopg2://` con las mismas credenciales.
3. V54 archiva todas las filas de los meses afectados, incluido el snapshot original del día 1, en
   `fide.player_rating_history_daily_archive`. Consolida cada mes con los ratings de la última observación
   (incluidas bajas a NULL), conserva los últimos contadores no nulos y agrega una restricción de día 1.
   Archiva los checkpoints diarios en `fide.history_daily_checkpoint_archive` y los elimina de la tabla activa.
4. Antes del **primer** reproceso, invalidar los checkpoints históricos PAR anteriores a esta corrección
   para que una reanudación posterior no salte meses que aún tienen partidas vacías. Ejecutar una sola vez:

   ```sql
   DELETE FROM fide.history_import_checkpoint
   WHERE period >= DATE '2021-01-01'
     AND country_filter = 'PAR'
     AND period_scope <> 'daily_change_sync';
   ```

5. Ejecutar en el contenedor o entorno nuevo, apuntando a producción:

   ```bash
   python -m scripts.run_import_history --since 2021-01 --country PAR --skip-completed
   ```

   Repetir ese mismo comando si se interrumpe o quedan `periods_failed`. No volver a borrar los
   checkpoints durante la reanudación. Para incluir afiliados, usar `--include-club-affiliates` y borrar
   inicialmente la clave `PAR|club_affiliates` en vez de `PAR`.
6. Validar antes de reactivar los jobs:

   ```sql
   SELECT count(*) FROM fide.player_rating_history WHERE EXTRACT(DAY FROM period) <> 1;
   -- Debe ser 0.
   SELECT h.period, count(*) AS jugadores,
          count(h.games) AS std_con_partidas,
          count(h.rapid_games) AS rpd_con_partidas,
          count(h.blitz_games) AS blz_con_partidas
   FROM fide.player_rating_history h
   JOIN fide.players p USING (fideid)
   WHERE p.country = 'PAR' AND h.period >= DATE '2021-01-01'
   GROUP BY h.period ORDER BY h.period;
   SELECT period, rows_upserted FROM fide.history_import_checkpoint
   WHERE country_filter = 'PAR' AND period >= DATE '2021-01-01'
     AND period_scope <> 'daily_change_sync' ORDER BY period;
   ```

   Revisar todos los meses y el resultado de la corrida. Una modalidad puede faltar para un jugador;
   no convertir NULL a 0 indiscriminadamente. Las partidas 0 publicadas por FIDE se conservan como 0.

La sincronización diaria actualiza el snapshot del primer día del **mes de observación**. Compara tres
ratings y tres contadores, escribe también cuando solo cambian las partidas y reemplaza el estado de
ese mes. No conserva una cronología dentro del mes; las observaciones antiguas quedan en el archivo
de V54. El backfill sigue aportando los snapshots densos oficiales para los meses históricos.
El despliegue y el reproceso de producción se ejecutan después de publicar la imagen; las mediciones
siguientes usaron exclusivamente una base temporal.

## Verificación y mediciones

Las pruebas usan fixtures reducidos y HTTP local. La integración PostgreSQL requiere una base
**descartable llamada `history_test`** (los tests reinician su esquema `fide`):

```bash
TEST_HISTORY_DATABASE_URL=postgresql://postgres:history-test@localhost:55439/history_test python -m pytest
```

La suite pasó en Python 3.14 nativo y dentro de la imagen arm64 con Python 3.12.
Incluye interrupción/reanudación, fallo SQL entre meses, sesiones concurrentes, sockets sin cabeceras
ni cuerpo, caché truncada, archivo sin enlaces y normalización de fechas. El test de V54 requiere el
monorepo; en el repositorio del scraper aislado se omite únicamente esa migración del backend.

Medición del 7 de diciembre de 2026, Apple Silicon nativo, Python 3.14. PostgreSQL 16 temporal en Docker,
`--country PAR`, un worker y pausa 0. El baseline usa el parser anterior sin prefiltro; se compara la
igualdad de todos los campos de los jugadores seleccionados, incluidas las partidas.

| Fuente | Antes | Después | Mejora | Igualdad |
|---|---:|---:|---:|---|
| XML local estándar, 153.688.561 bytes, 859 PAR | 8,773 s | 1,176 s | 7,46× | Todos los campos |
| Abril 2026, tres XML oficiales, 362.000.665 bytes, 1.960 filas entre modalidades | 20,589 s | 2,805 s | 7,34× | Todos los campos |
| Enero 2005, TXT legado, 4.750.653 bytes, 77 PAR | 0,110 s | 0,018 s | 6,07× | Todos los campos |
| Abril 2026, importación completa con ZIP en caché: extracción + parseo + upserts + commit | — | 4,203 s | Objetivo <15 s | 1.960 upserts |

La importación fría de abril descargó 32.384.176 bytes en tres ZIP y terminó en unos 31 s;
la latencia de red varía. Las mediciones de parseo excluyen la descompresión y la BD; la fila de
importación completa incluye ambas. No se extrapola a otras máquinas ni a todos los meses.

Reproducir sin red con archivos descargados:

```bash
python -m scripts.benchmark_history data/exports/cache/2026-04-01 --country PAR
python -m scripts.benchmark_history enero2005.txt --legacy --country PAR
```

La compilación local con `docker buildx build --platform linux/amd64,linux/arm64 --output type=oci,dest=/tmp/fide-image.tar .`
verificó las dos arquitecturas. El workflow `image.yml` publica ambas en GHCR al recibir un tag `v*`
o una ejecución manual. Para el registro Docker Hub usado por producción, publicar explícitamente:

```bash
docker buildx build --platform linux/amd64,linux/arm64 -t jhonybenitez/squareone-fide-scraper:$(cat VERSION) --push .
```

## Panel de administración

En `/admin-ui` podés comprobar y ejecutar el reproceso sin usar SQL ni terminal. Ingresá con
`FIDE_SCRAPER_API_KEY`; se valida contra `/admin/ping` y se conserva solo en `sessionStorage` hasta
cerrar la sesión del navegador o pulsar **Salir**. Todos los datos y acciones requieren API key y
respetan la allowlist del servicio.

1. En **Cobertura**, elegí país y mes inicial. Revisá filas, partidas por modalidad, checkpoints y
   fechas fuera del día 1. Los conteos usan la federación del catálogo actual; los checkpoints se
   buscan por el filtro exacto: `PAR` o, marcando "Checkpoints con afiliados a clubes", `PAR|club_affiliates`
   (el que usa producción). Las caídas de jugadores
   y la cobertura de partidas son señales para revisar, no pruebas automáticas de un error.
2. El **paso 4 del reproceso de producción** puede hacerse desde **Acciones → Reset de checkpoints**:
   elegí `PAR`, `2021-01` y, si corresponde, el filtro con afiliados. Consultá la cantidad sin modificar
   nada y escribí `RESET PAR 2021-01` para confirmar. Se excluyen siempre los checkpoints de
   `daily_change_sync`; las filas del historial no se borran. Hacerlo una sola vez antes del reproceso.
3. En **Acciones → Backfill histórico**, elegí desde `2021-01`, país y el mismo filtro de afiliados.
   Dejá **Omitir meses completados** marcado para poder retomar. Se permite elegir 1–3 workers y
   descargar sin caché. Los parámetros se resumen antes de confirmar.
4. **Estado** sigue el proceso cada 3 segundos sin recargar y muestra sus resultados: meses importados,
   fallidos, no publicados y omitidos. Para continuar un job con errores, usá **Reintentar meses
   pendientes**: reutiliza sus parámetros, incluido `since`, con `skip_completed: true`.
5. **Caché** muestra ZIP, tamaños y fechas por mes. Se puede borrar un mes previa confirmación, sin
   alterar el historial. Durante un job activo se deshabilitan las acciones y el backend protege las
   operaciones con 409. Los jobs no sobreviven a reinicios; los checkpoints y la caché sí.

Ver [Panel de administración en DEPLOYMENT.md](DEPLOYMENT.md#panel-de-administración) para detalles
de acceso, seguridad y despliegue. El panel no ejecuta acciones del backend Quarkus.
