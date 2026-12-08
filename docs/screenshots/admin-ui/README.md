# Verificación del panel

Capturas en Chrome a **1280 × 900** y **375 × 812** (las imágenes incluyen la página completa).
Se usó una base PostgreSQL 16 descartable `history_test`, con jugadores, checkpoints, jobs y ZIP
locales de prueba. No se consultó FIDE ni se modificó producción.

| Sección | Escritorio | Móvil |
|---|---|---|
| Estado | [1280 px](estado-1280.png) | [375 px](estado-375.png) |
| Cobertura | [1280 px](cobertura-1280.png) | [375 px](cobertura-375.png) |
| Acciones | [1280 px](acciones-1280.png) | [375 px](acciones-375.png) |
| Caché | [1280 px](cache-1280.png) | [375 px](cache-375.png) |

También se guardó el [backfill en curso](progreso-375.png).

Se verificó manualmente:

- Clave incorrecta: 401, cero entradas en sessionStorage y dashboard oculto.
- Clave válida: carga de las cuatro secciones. A 375 px el documento no desborda;
  la tabla de cobertura se desplaza horizontalmente dentro de su contenedor.
- Backfill de noviembre y diciembre de 2026 desde caché local: confirmación, progreso de 1/2 meses,
  botones de acción deshabilitados y finalización automática con 768 upserts, sin recargar.
- Reset: vista previa de dos checkpoints, confirmación deshabilitada ante una frase incorrecta,
  borrado con la frase exacta y actualización de cobertura.
- Reintento desde el job fallido: conserva `since` y fuerza `skip_completed`, completa los dos meses.
- Borrado de caché de octubre con confirmación y actualización de la lista.
- Salir: clave eliminada de sessionStorage, datos retirados del DOM y dashboard oculto.

Pruebas automatizadas: **96 passed** con `TEST_HISTORY_DATABASE_URL`; **87 passed, 9 skipped** sin
esa variable. Las nueve omitidas requieren PostgreSQL. Solo se usaron fixtures y HTTP local.

La imagen se compiló y comprobó con Python 3.12/arm64: incluye `VERSION` 1.2.0 y los assets del panel.
