# CLAUDE.md

Guía para Claude Code al trabajar en este repositorio.

## Qué es esto

SaaS multi-tenant para lavaderos y talleres de detailing: rubros híbridos que prestan servicios y venden
productos (F9). Ningún servicio queda fijo en el código: cada negocio define los suyos; la app aporta el
vocabulario del rubro (`docs/GLOSARIO-RUBRO.md`). Nace del sistema real que opera
**Sola CleanCars** (Google Sheet + Apps Script), que es la fuente de las reglas de negocio; la app no
depende de que Sola la use.

**Criterio de éxito de la primera entrega:** uno o dos negocios reales en beta (lavadero o detailing)
operan **una semana completa solo con la app**. El MVP **no** se declara terminado porque "la app
funciona". Ante cualquier duda de alcance, la pregunta es: *si esto falta, ¿un negocio beta tiene que
salir de la app para hacerlo?* Si sí, entra. Si no, va a v2.

## Estado actual

**Fases 1 (spec), 2 (infraestructura) y 3 (dominio) completas.** Hay backend (FastAPI, auth con cookies
httpOnly, RLS en todas las tablas, el dominio de turnos, jobs, cobros y cotizaciones con su aislamiento
probado) y frontend (Next.js, login/registro/panel vacío, cola offline, PWA).

**Fase 4 completa** (contrato: `docs/adr/FASE-4-CONTRATO.md`): cuentas de empleados y perfiles de
permisos, configuración y seña (global y por servicio), servicios con plantillas y búsqueda, catálogo de
vehículos, personalización y wizard de alta; checkpoint en staging hecho el 2026-11-11.

**Fase 5 completa** (contrato: `docs/adr/FASE-5-CONTRATO.md`): contrato, motor de disponibilidad y
configuración de agenda (5.1), turnero público (5.2) y bandeja del dueño (5.3); checkpoint en staging
hecho el 2026-11-16. **Fase 6 completa** (contrato: `docs/adr/FASE-6-CONTRATO.md`): API de agenda y
operación del job (6.1), cola offline endurecida (6.3) y pantallas de agenda y operación (6.2);
checkpoint en staging hecho el 2026-11-30 (lavado completo en modo avión y carga retrospectiva, ambos OK).
**Fase 7 construida y mergeada** (contrato: `docs/adr/FASE-7-CONTRATO.md`): caja con propinas, "cobrar y
entregar", resumen del día, libro, bolsa de propinas, deudas y cierres opcionales (7.1, migración 0012);
clientes y vehículos con búsqueda, ficha, historial y correcciones (7.2); pantallas de caja (7.3) y de
clientes (7.4); alta de un auto nuevo desde la ficha (7.5); la patente se guarda en mayúsculas (#43, migración 0013, hallazgo del T4). T3 y `/code-review` resueltos; `make test-pg` completo en verde (994). Checkpoint
T4 en staging el 2026-12-02: un turno cobrado con propina cuadra con el libro, cierre de efectivo con
faltante y su anulación, y búsqueda de clientes, todo OK; quedan sin probar «Principal» y «Corregir» de
la ficha.

El **relevamiento de la planilla del 2026-11-10** sumó al MVP fidelidad y avisos por WhatsApp (F7C nueva),
propinas (F7), reglas horarias por servicio, bloqueos y lista de espera (F5) y carga retrospectiva (F6).

Roadmap completo: `docs/ROADMAP.md`.

```
F1 Spec → F2 Infra → F3 Dominio → F4 Onboarding → F5 Turnero
       → F6 Operación → F7 Caja/CRM → F7B Costos → F7C Fidelidad y WhatsApp → F8 Go-live beta
       → F9 Productos y ventas
```

> ⚠️ **`docs/spec/` y `docs/legacy/` no están en este repositorio.** Son local-only (ver `.gitignore`):
> contienen datos personales de clientes reales y el código del sistema en producción de Sola CleanCars.
> Las referencias a esos archivos que siguen son válidas en la copia de trabajo, no en el repo publicado.

## Jerarquía de autoridad

Cuando dos fuentes se contradicen, gana la de más arriba:

1. **`docs/spec/05-decisiones-producto.md`** — decisiones del dueño. Mandan sobre todo lo demás.
2. **`docs/spec/02*-reglas-*.md`** — lo que el código legacy hace hoy, citado a función y offset.
3. **`docs/legacy/appsscript/turnero_publico/`** — la fuente canónica: 15 archivos copiados de las celdas
   `TURNERO_PUBLICO!B14..B37` (export del 2026-11-10, redactado). `CELDAS.txt` dice qué celda es cada uno.
4. Textos de ayuda y notas dentro de la planilla — **frecuentemente desactualizados**, no son autoridad.

El código desplegado **no coincide del todo** con el de las celdas y falta exportar el proyecto real de
Apps Script: ver `docs/spec/00-fuente-canonica.md`. El `docs/spec/` de F1 se perdió al mover el repo
(2026-11-10) y se reconstruyó; qué se perdió está en `docs/spec/README.md`.

> ⚠️ `Code.gs`, `CodeParte2.gs` y `Admin.gs` están **minificados en una sola línea**. Citalos por
> **nombre de función + offset de carácter**, nunca por número de línea.

## Cómo se trabaja

Cada fase corre el mismo ciclo, con equipos de agentes en paralelo acotados a directorios disjuntos:

```
T1 CONTRATO  → T2 CONSTRUCCIÓN (paralelo) → T3 VERIFICACIÓN → T3b /code-review → T4 CHECKPOINT humano
```

Reglas que no se negocian:

- **Un dueño por carpeta.** Dos agentes nunca escriben el mismo archivo al mismo tiempo.
- **El contrato va primero.** Schemas y tests de aceptación antes de implementar.
- **El frontend no adivina tipos** — `openapi-typescript` genera desde el OpenAPI del backend.
- **El tester de aislamiento es un agente distinto del implementador.**
- **`/code-review` es compuerta**, no sugerencia: ningún hallazgo llega abierto al checkpoint sin
  resolver o diferir con motivo escrito.
- **Ninguna fase cierra en rojo.**

## Origen de la infraestructura

La capa de infraestructura se porta **a mano** desde Véktor (`~/dev/vektor/Vektor/`), un SaaS
multi-tenant en producción del mismo dueño. **No es un fork ni un monorepo compartido.**

Piezas de alto valor identificadas (detalle y rutas en `docs/ROADMAP.md`, Fase 2):

- `_savepoint.py` — resuelve el flush implícito de `begin_nested()` y clasifica violaciones de unique
  en Postgres *y* SQLite. Caro de redescubrir.
- `conftest.py` — engine session-scoped + savepoint-rollback. Suite de minutos en vez de horas.
- `offlineQueueStore` + `useOfflineSubmit` — cola offline idempotente, hecha a medida para cargar un
  lavado sin señal.
- `lib/api.ts` — refresh de token single-flight.
- `migrate.sh` + `migrate_preflight.py` — deploy fail-safe que dice contra qué base migró.

**Deuda de Véktor que NO se hereda** (13 ADRs en `docs/adr/`): `TenantMixin` real, RLS cableado de
verdad, un solo flavor de soft-delete, PK siempre `id`, roles como Enum, paginación única,
`ruff format` desde el commit 1, cobertura desde 80%, cookie httpOnly con middleware real,
shadcn/ui + react-hook-form, PWA desde el día 1, staging real, tipos generados del OpenAPI.

## Decisiones de arquitectura ya tomadas

- **Ocupación por intervalo, no por slot.** `resources` (puestos) + `[start_at, end_at)` con
  `EXCLUDE USING gist` sobre `tstzrange`. Los servicios duran 60/90/120/300 min y puede haber varios
  puestos. Un `UNIQUE (business_id, slot)` **no sirve**.
- **`bookings` y `jobs` son dos tablas.** Un ingreso sin turno crea un job sin booking.
- **`job_events` es append-only y es la fuente de verdad** de las transiciones; `jobs.status` es caché
  del último evento. `occurred_at` lo pone el cliente (momento del toque), distinto de `created_at`.
- **La inspección es opcional** y vive en `job_inspections` (0..1 por job, nullable). Un job se abre,
  cierra y cobra sin tocarla. *No reconstruir `CONTROL_INICIO`.*
- **Aislamiento multi-tenant:** RLS de Postgres es la primera red, los tests la segunda. Recurso ajeno
  devuelve **404, nunca 403** (no filtrar existencia).

## Trampas del legacy: extraer para NO reproducir

Estas están verificadas contra el código, no supuestas. El sistema nuevo debe hacer lo contrario:

| Trampa | Qué hace el legacy |
|---|---|
| `parseMoney_` | `"20.000"` → `20`. Error de factor 1000 con formato argentino. `"abc"` → `0` silencioso. |
| Auth del panel | **No existe.** El PIN nunca se lee y el panel arranca solo sin mostrar login. En el panel móvil (2026-11) el PIN solo se guarda en el navegador y el servidor no lo verifica: `/exec?view=admin` abre sin PIN. |
| `CLIENTES` | Se borra entera y se reconstruye desde las transacciones en cada cierre de servicio. |
| Identidad de cliente | Tres políticas de normalización de teléfono en la misma operación. El teléfono **no debe ser PK**. |
| Parámetros | 7 valores de `CONFIGURACION` se muestran configurables y el código nunca los lee. |
| Comisiones | `getCommissionRate_` lee el rango hardcodeado `A28:C31`; insertar una fila rompe todo en silencio. |
| Cobro | No hay cobro parcial ni medios múltiples; un segundo cobro pisa al primero sin sumar. |
| Avisos por WhatsApp | El disparador de cada 30 min reintenta la misma plantilla sin tope ni espera: 383 errores contra 1 envío bueno en `AVISOS_LOG`. |

Detalle completo y citas en `docs/spec/02-reglas-negocio.md`.

## Zonas sin validación empírica

Reglas que salen **solo del código**, sin un dato real que las respalde. Confirmar contra la operación
antes de implementar:

- `CANCELACIONES`, `LISTA_ESPERA`, `DISPONIBILIDAD_SEMANAL` — vacías. Lista de espera y disponibilidad
  especial **entran al MVP igual** (decisión del 2026-11-10): sus reglas salen solo del código.
- `COTIZACIONES` — 1 fila, cargada a mano. **El flujo de cotización no existe en el código**: es
  insert-only y nunca se vuelve a leer. D-006 se diseña, no se copia.
- `EMPLEADOS`, `PAGOS_EMPLEADOS`, `RETIROS_DUEÑO` — sin una sola línea de código que las toque.
- La resolución de señas no tiene cierre: `DEVUELTA` y `RETENIDA` no existen en ningún `.gs`.

## Seguridad y datos

- **No versionar secretos.** El PIN de administración de la planilla está redactado como
  `«REDACTADO»` en los documentos. No reintroducirlo.
- **La patente es el PII fuerte de este dominio** — equivale al CUIT en Véktor. Va en el scrubbing de
  Sentry (`_PATENTE_VALUE_RE`).
- `docs/legacy/` es **evidencia de solo lectura**. No editar esos archivos.

## Comandos

El `Makefile` está en la raíz (`make help` lista todo):

```bash
make check          # formato, ruff/eslint, mypy strict + tsc, pre-commit
make test-cov       # pytest ≥80% + jest con cobertura
make test-pg        # migraciones y tests RLS contra Postgres real (docker)
make openapi-check  # openapi.json y tipos del frontend al día
cd frontend && npm run build
```

Si el puerto 5432 está ocupado (el Postgres de Véktor), `POSTGRES_PORT=5434 make test-pg`.

## Idioma

Documentación, commits y comunicación en **español rioplatense**. Identificadores de código y
mensajes de error de sistema en inglés.
