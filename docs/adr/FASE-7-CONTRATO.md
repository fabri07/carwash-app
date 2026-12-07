# Contrato — Fase 7: caja, clientes y vehículos

**Fecha:** 2026-11-30 · **Tiempo:** T1. Se congela al entrar a T2 de cada PR; cambiarlo después es reabrir
la fase con el dueño.

**Objetivo:** cerrar el circuito del dinero y el historial del cliente. Que el negocio cobre (con propina
y "cobrar y entregar"), vea la caja del día cuadrada contra lo que tiene en la mano, sepa quién le debe, y
encuentre a un cliente por patente o teléfono con su historial.

**Invariante madre del dinero:** *un cobro nunca se duplica, nunca se pierde, siempre cuadra.*

**Fuentes:** `docs/ROADMAP.md` (Fase 7), `docs/adr/FASE-3-CONTRATO.md` (§1.5 `payments`/`cash_movements`,
adendas C2/C3, respuestas 10 y 12), `docs/adr/FASE-6-CONTRATO.md` (`JobService`, cobro en 2 toques),
`docs/spec/05-decisiones-producto.md` (D-013) y `docs/spec/02-reglas-relevamiento-2026-11.md` (R-N6,
local-only).

> **Alcance, contrastado con el roadmap.** El pedido de arranque nombraba "caja diaria, clientes y
> fidelidad". La **fidelidad es F7C** (D-011, `docs/ROADMAP.md`), no F7: F7 solo deja lista la definición
> de "lavado cobrado" que F7C va a reusar (§5.4). Gastos y retiros son F7B; avisos por WhatsApp, F7C.

> **Lo que ya existe y no se rehace.** `payments` (1:N, comisión con la tasa snapshot del medio,
> `UNIQUE (tenant_id, idempotency_key)`) y `cash_movements` (un movimiento vivo por pago);
> `create_payment` / `void_payment_row`; `JobService.record_payment` y `void_payment` (saldo derivado,
> `JOB_SETTLED` encadenado, anular no reabre el job); `POST /jobs/{id}/payments` y su `void`; permisos
> `COBROS_REGISTRAR`, `COBROS_ANULAR`, `CAJA_VER`, `CLIENTES_VER`, `CLIENTES_EDITAR`, `REPORTES_VER`;
> `customers`, `vehicles`, `customer_vehicles`, `CustomerService`/`VehicleService`. **Lo que falta:** ninguna
> ruta de caja ni de clientes, ninguna propina, ningún cierre de caja, ninguna pantalla.

---

## 0. Decisiones

Por defecto (las decisiones D-013 y la respuesta 10 de F3 ya son del dueño; el resto el dueño las puede
cambiar antes de T2):

| # | Decisión |
|---|---|
| D7-1 | **Propina = un `payments` con `kind = PROPINA`**, atado a un job, con su propio medio y su comisión. No es tabla aparte: reusa idempotencia, comisión, movimiento de caja y anulación. La contrapartida es el invariante M4 (§4). |
| D7-2 | **"Cobrar y entregar" es una sola acción**: cobra el saldo (por defecto completo), registra la propina opcional con su medio y retira el auto. Sigue siendo 2 toques (abrir, confirmar). |
| D7-3 | **Apertura y cierre de caja opcionales, por medio de pago** (respuesta 10 de F3: "mejor que esté disponible"). Un negocio que no los usa no ve nada distinto. El "efectivo" no es un código fijo: el dueño elige sobre qué medio hace el arqueo. |
| D7-4 | **La comisión de una `DEVOLUCION` no entra al neto** hasta la integración con Mercado Pago (pregunta 12 de F3, sigue abierta). Se guarda como hoy y los reportes la muestran aparte como informativa. |
| D7-5 | **Facturado** = total pactado de los jobs terminados (`FINALIZADO`, `COBRADO`, `RETIRADO`) por **día de `finished_at`**, en la zona del negocio. Un job en proceso todavía no se factura; `CANCELADO_DEMORA` nunca. |
| D7-6 | **Las estadísticas del cliente se derivan al leer, nunca se guardan** (la trampa de `CLIENTES`: tabla reconstruida en cada cierre). Sin fusión de clientes ni baja de clientes en F7. |
| D7-7 | **La bolsa de propinas solo se muestra**: el dueño la reparte a mano. Registrar el reparto como pago a empleados es F7B. |

---

## 1. Permisos

Se reusan los que existen; no hay migración de perfiles.

| Acción | Permiso |
|---|---|
| Cobrar, cobrar y entregar, registrar propina | `COBROS_REGISTRAR` |
| Anular un cobro o una propina | `COBROS_ANULAR` |
| Ver caja del día, movimientos, deudores, bolsa de propinas | `CAJA_VER` |
| Abrir o cerrar la caja de un medio | `CAJA_VER` + `COBROS_REGISTRAR` |
| Exportar CSV de movimientos | `CAJA_VER` |
| Buscar y ver clientes y vehículos | `CLIENTES_VER` |
| Crear o editar cliente, corregir vehículo, vincular auto | `CLIENTES_EDITAR` |
| Exportar CSV de clientes (lleva PII) | `REPORTES_VER` |

Recurso ajeno devuelve **404, nunca 403**. Cada método nuevo se registra en
`tests/security/_intentos_servicios.py`, y la tabla ruta → permiso se congela en
`tests/meta/test_permisos_caja_clientes.py` (como `test_permisos_operacion.py` en F6).

---

## 2. Base de datos (migración `0012_caja_f7`, PR 7.1)

1. `payment_kind` suma `PROPINA`; `cash_movement_kind` suma `PROPINA`. `ALTER TYPE … ADD VALUE` no
   se usa en la misma transacción: la migración no inserta propinas.
2. `CHECK` en `payments`: `kind <> 'PROPINA' OR job_id IS NOT NULL` (una propina siempre es de un job).
3. Tabla `cash_closings` (cierre y arqueo opcional): `business_date` (fecha local), `payment_method_id`
   (FK compuesta, X4), `opening_cents` (lo que había al abrir), `expected_cents` (**snapshot** de lo que
   decía el sistema al cerrar), `counted_cents` (lo que se contó), `difference_cents` (= contado −
   esperado, derivado y guardado como snapshot), `notes`, `actor_user_id`, `idempotency_key`,
   `VoidableMixin`. `UNIQUE` vivo por `(tenant_id, business_date, payment_method_id)`; corregir un cierre
   = anularlo (`ERROR_DE_CARGA`) y cargar otro. `counted_cents >= 0`, `opening_cents >= 0`.
4. RLS (`ENABLE` + `FORCE`) y `GRANT SELECT, INSERT, UPDATE` para `carwash_app` en la tabla nueva, con
   `test_migracion_0012_pg.py`. La subida es idempotente; la bajada **corta** si hay `PROPINA` o cierres
   vivos (no se pierde plata en silencio). Sin relleno: no necesita `NO FORCE`.

Sin otras tablas: clientes y vehículos ya existen. Un índice por `payments(tenant_id, occurred_at)`
solo si una medición lo pide (decenas de cobros por día no lo necesitan).

---

## 3. Endpoints (prefijo `/v1`, 7.1 caja y 7.2 clientes)

Todo importe viaja y se responde en **centavos enteros**; ningún `float` en el contrato ni en los
cálculos. Toda fecha "del día" es del negocio (`tenants.timezone`), no del navegador.

### 3.1 Cobro, propina y "cobrar y entregar" (7.1)

- `POST /jobs/{id}/payments` — ya existe; no cambia. **Rechaza `kind = PROPINA`** (la propina tiene su ruta).
- `POST /jobs/{id}/tips` — una propina: `amount_cents > 0`, `payment_method_id`, `Idempotency-Key`,
  `occurred_at`. Vale en `FINALIZADO`, `COBRADO` y `RETIRADO` (se puede dejar después de cobrar); no en
  `CANCELADO_DEMORA` ni antes de terminar. No cambia el estado, ni el saldo, ni el total.
- `POST /jobs/{id}/charge-and-deliver` — cobra el saldo, la propina opcional y retira, en **una
  transacción**: `{payment_method_id, amount_cents?, tip?: {amount_cents, payment_method_id}, occurred_at}`.
  Exige `FINALIZADO`. `amount_cents` ausente = el saldo completo; **presente, tiene que ser exactamente el
  saldo** (R-N6; un cobro parcial va por `/payments` y no entrega). Claves derivadas de la del llamador
  (`:saldo`, `:tip`, `:pickup`), como la carga retrospectiva de F6 (§12.5): reenviar la acción entera no
  duplica nada, y un reenvío tras caída a mitad completa lo que falte.
- `POST /jobs/{id}/payments/{pid}/void` — ya existe; **anula también propinas** (mismo flujo: anula el pago
  y su movimiento de caja, motivo obligatorio, evento `PAYMENT_VOIDED`).

### 3.2 Caja (7.1, `CAJA_VER`)

- `GET /cash/day?date=` — resumen del día (§5.1): facturado, cobrado, pendiente, comisiones, propinas, y la
  **caja por medio** (entradas, salidas, neto, comisión, neto menos comisión) con su cierre si existe.
- `GET /cash/movements?from=&to=&payment_method_id=&kind=&page=` — libro de movimientos vivos, paginado
  (ADR-0006), con el cobro y el job de origen. Rango máximo 93 días (422 si se pasa).
  `GET /cash/movements/export.csv` — mismos filtros, mismo orden, **sin paginar**, con tope de 10 000
  filas y `truncated` informado en un encabezado.
- `GET /cash/tips?from=&to=` — la **bolsa común** del período: total, por medio, comisión de cada medio y
  neto, y el detalle (job, patente enmascarada a los últimos 3, medio, importe).
- `GET /cash/debts?page=` — jobs terminados con saldo > 0 (el "debe"), del más viejo al más nuevo, con
  cliente, patente, total, pagado y saldo. Se cobra con `POST /jobs/{id}/payments`.
- `POST /cash/closings` — `{business_date, payment_method_id, opening_cents, counted_cents, notes?}` con
  `Idempotency-Key`. El servidor calcula y guarda `expected_cents` (§5.2). 409 `CLOSING_EXISTS` si ya hay
  uno vivo para ese día y medio. `POST /cash/closings/{id}/void` con motivo.

### 3.3 Clientes y vehículos (7.2, sin migración)

- `GET /customers?q=&page=` — búsqueda tolerante por nombre, teléfono o patente (§5.5), paginada. Cada
  renglón: nombre, teléfono, vehículos (patente y modelo) y las tres estadísticas (§5.3).
- `GET /customers/{id}` — ficha: datos, vehículos vigentes, estadísticas, deuda.
- `GET /customers/{id}/jobs?page=` — historial paginado (fecha, servicios, total, pagado, estado, patente).
- `POST /customers` — alta manual. `PATCH /customers/{id}` — nombre, teléfono, email, notas; un teléfono ya
  usado por otro cliente vivo es 409 `PHONE_TAKEN`.
- `GET /vehicles/lookup?plate=` — por patente: el auto, su cliente y su último trabajo (la búsqueda del
  operario). `PATCH /vehicles/{id}` — corregir patente (el `id` no cambia, R-C-008), marca, modelo, color,
  tamaño habitual, notas; patente repetida es 409 `PLATE_TAKEN`.
- `POST /customers/{id}/vehicles` y `DELETE /customers/{id}/vehicles/{vid}` — vincular y desvincular
  (cierra la vigencia, no borra el auto).
- `GET /customers/export.csv` — con `REPORTES_VER`.

Los cuerpos reusan `CustomerService`/`VehicleService`; una escritura nunca resuelve "por teléfono" en
silencio (la trampa de las tres normalizaciones): normaliza con `domain/phone.py` y falla si no es E.164.

---

## 4. Invariantes del dinero (los prueba el Tester-contable en T3)

| # | Invariante |
|---|---|
| M1 | **Nunca se duplica.** Todo alta de pago lleva `Idempotency-Key`; reenviar devuelve el mismo pago sin efectos. En `charge-and-deliver` valen las tres claves derivadas. Dos clientes con la misma clave sobre otra operación → 409 `CONFLICT` (nunca `DUPLICATE_IDEMPOTENT`, que la cola offline cuenta como éxito). |
| M2 | **Nunca se pierde.** Pago y movimiento de caja se crean y se anulan **en la misma transacción**; un pago vivo tiene exactamente un movimiento vivo (índice único que ya existe). Una caída a mitad de `charge-and-deliver` no deja un pago sin su movimiento. |
| M3 | **Siempre cuadra.** `cobrado del día` = Σ entradas − Σ salidas de `cash_movements` vivos de `COBRO` y `DEVOLUCION` del día; `caja del día` = eso más las propinas; ambas salen **de la misma consulta base** que `GET /cash/movements`, así que no pueden divergir. |
| M4 | **La propina no es parte del servicio, y no puede colarse por error.** Tres capas, las dos primeras ya en el código desde el PR 7.0: **(1)** `domain/deposit.py` tiene la lista blanca `SERVICE_PAYMENT_KINDS` (`SEÑA`, `SALDO`, `DEVOLUCION`) y `net_paid` **falla fuerte** ante cualquier otro tipo, en vez de sumarlo y bajar el saldo en silencio; **(2)** `PaymentRepository.list_for_job` solo devuelve pagos del servicio, así que la propina nunca llega a `net_paid`/`balance_due`; **(3)** `test_cada_tipo_de_pago_esta_clasificado…` exige que todo `PaymentKind` esté en `SERVICE_PAYMENT_KINDS` o en `NON_SERVICE_PAYMENT_KINDS`: 7.1 agrega `PROPINA` al segundo (y a la migración) y el test obliga a decidirlo. La propina se lee por su propio método (`list_tips_for_job`). Nunca cambia el estado del job ni dispara `JOB_SETTLED`. Los demás consumidores de `Payment.kind` (seña en la bandeja y en `deposits_paid`, `SALDO`/`DEVOLUCION` en la cancelación por demora) ya filtran por tipo explícito; 7.1 los revisa igual. |
| M5 | **La propina sí entra a caja y paga su comisión**, con la tasa snapshot **de su medio** (puede ser distinto del medio del servicio). |
| M6 | **Anular** un pago o una propina lo saca de caja, de la bolsa, de las comisiones y de los reportes; el job conserva su estado (adenda C3). Anular dos veces es un no-op idempotente o 409, nunca doble resta. |
| M7 | **Un solo redondeo por pago** (half-up al centavo, `apply_bps`). Los reportes suman las comisiones ya guardadas por pago: **nunca recalculan** una comisión sobre un total. Así Σ de los pagos = el total del reporte, al centavo. |
| M8 | **El día es del negocio.** Un cobro a las 23:59 y otro a las 00:01 (hora local) caen en días distintos aunque en UTC sean el mismo; el cambio de horario no existe en Argentina pero la zona sale de `tenants.timezone`, nunca fija. |
| M9 | **Enteros de punta a punta.** Centavos en la base, en la API y en los CSV (con el importe en pesos con coma decimal como columna aparte, para quien lo abre en una planilla). Ningún `float`. |
| M10 | **Concurrencia.** Dos `charge-and-deliver` simultáneos sobre el mismo job: uno gana, el otro recibe 409 `INVALID_TRANSITION` o devuelve el mismo resultado si comparten clave. Nunca sobrecobro (ya garantizado por `_check_amount` bajo el lock del job). |
| M11 | **Un cierre de caja es un registro, no un cálculo.** Guarda lo esperado **al momento de cerrar**; cobros posteriores no lo reescriben. La diferencia se muestra, nunca se "corrige" sola. |

---

## 5. Reglas de los reportes y de los clientes

### 5.1 Caja del día — definiciones (una sola vez, en `application/services/cash_service.py`)

| Concepto | Definición |
|---|---|
| **Facturado** | Σ `total_agreed` de jobs vivos en `FINALIZADO`/`COBRADO`/`RETIRADO` con `finished_at` en el día local (D7-5). No incluye propinas. |
| **Cobrado** | Σ pagos vivos `SEÑA` + `SALDO` − `DEVOLUCION` con `occurred_at` en el día. Incluye señas de turnos de otros días (plata que entró hoy). **Sin propinas.** |
| **Propinas** | Σ pagos vivos `PROPINA` con `occurred_at` en el día. |
| **Pendiente** | Σ saldos > 0 de jobs facturables **hoy mismo** (al momento de la consulta), de cualquier fecha: el "debe" acumulado. Además `pending_generated_cents` = la parte de jobs del día y `arrears_cents` = la **mora** (la parte que ya salió del mostrador: `COBRADO`/`RETIRADO` con saldo). |
| **Comisiones** | Σ `commission_cents` de pagos vivos `SEÑA`/`SALDO`/`PROPINA` del día (D7-4: las de `DEVOLUCION` van aparte, informativas). |
| **Caja del día (por medio)** | Σ entradas − Σ salidas de `cash_movements` vivos del día, **incluye propinas**. *Enmienda F7B (2026-12-02):* también incluye las salidas de gastos, retiros y pagos a personal (`GASTO`, `RETIRO`, `PAGO_EMPLEADO`); es lo que el arqueo ya esperaba. |
| **Neto del día** | Caja del día − comisiones. *Enmienda F7B:* con egresos deja de ser «neto de cobros»; la pantalla lo rotula «Caja neta de comisiones». |

Lo cobrado de un job retrospectivo cae en el día de su `finished_at` (el cobro lleva esa hora, F6 §12.5).

### 5.2 Apertura, cierre y arqueo

- Es opcional por medio. `expected_cents = opening_cents + Σ entradas − Σ salidas vivas del medio en el día`
  (incluye propinas de ese medio), calculado **al cerrar** y guardado (M11).
- `difference_cents = counted_cents − expected_cents`. Sobrante o faltante se **muestra**; F7 no genera
  ningún ajuste automático (`CashMovementKind.AJUSTE` queda para quien lo necesite en F7B).
- Un día sin cierre se ve igual, con un aviso "sin cerrar" solo si el negocio ya cerró algún día.

### 5.3 Ficha del cliente: estadísticas derivadas

- **Lavados** = jobs del cliente que son un *lavado cobrado* (§5.4). **Facturado** = Σ `total_agreed` de
  esos jobs. **Última visita** = el `finished_at` más reciente entre los jobs terminados del cliente.
- **Deuda** = Σ saldos > 0 de sus jobs terminados.
- Se calculan en la consulta; no hay columnas ni tablas de acumulados. Un cliente sin jobs devuelve 0 y
  `null`, nunca error.

### 5.4 "Lavado cobrado" (definición única; F7C la reusa para los sellos)

Un job vivo en estado `COBRADO`, o en `RETIRADO` con saldo derivado ≤ 0. **No se usa `settled_at`** (R4 de
F3: queda `NULL` en un `RETIRADO` cuya deuda se cobró después). Anular un cobro que deja saldo > 0 saca al
job de esta definición sin reabrirlo, y por eso descuenta, en F7C, su sello.

### 5.5 Búsqueda

- **Patente:** se normaliza con `domain/plate.py` (mayúsculas, sin guiones ni espacios) y busca por
  coincidencia exacta, y por prefijo desde 3 caracteres.
- **Teléfono:** solo dígitos; coincide por sufijo desde 6 dígitos contra `phone_e164`
  (`0351 15 …`, `+54 9 351 …` y `351…` encuentran lo mismo).
- **Nombre:** sin tildes ni mayúsculas, por subcadena (la búsqueda tolerante de `domain/search.py`).
- La consulta es parametrizada (un `%` o `_` del usuario se escapa) y se limita a 50 resultados por página.

---

## 6. Frontend (7.3 y 7.4)

- **7.3 — Caja** (`app/(protected)/caja/`, `features/caja/`): resumen del día con selector de fecha (hoy por
  defecto, zona del negocio), caja por medio, "debe", bolsa de propinas, libro de movimientos con filtros y
  CSV, apertura y cierre opcionales con el arqueo y su diferencia. Además, en la pantalla de operación de F6
  (`features/operacion/`), el **diálogo de cobro** suma la propina opcional y el botón "Cobrar y entregar":
  **excepción acordada a "un dueño por carpeta"**, secuencial (7.3 sale de `main` ya con F6 mergeada y nadie más
  toca esos archivos).
- **7.4 — Clientes** (`app/(protected)/clientes/`, `features/clientes/`): buscador (patente y teléfono primero,
  es como el operario busca), ficha con vehículos, estadísticas, deuda e historial; alta y edición; corregir
  patente; vincular auto.
- **Registros** (tablas, filtros, CSV) con el patrón de Véktor: tabla paginada con filtros en la URL.
- Toda acción de cobro va por `useOfflineSubmit` (el id del ítem de la cola **es** la `Idempotency-Key`; un
  409 duplicado cuenta como éxito, un `CONFLICT` no). Targets táctiles ≥ 44 px en cobro y clientes.
- Los importes se muestran con `format_ars`-equivalente en el front y se **tipean** con el parser es-AR
  (`"20.000"` es veinte mil, nunca veinte; lo ambiguo se rechaza). Nada de `parseFloat`.
- Los tipos salen de `openapi-typescript`; el front no escribe tipos a mano.

---

## 7. Casos borde

- **Mes/día sin movimientos:** todo en 0, nunca error ni `null` en un importe.
- **Cobrar y entregar sin saldo** (ya pagado por la seña): cobra 0 → no se crea pago de saldo (un pago es
  siempre > 0); la propina y el retiro sí se hacen.
- **Propina sin cobro de saldo** (cobrado antes): vale por `POST /jobs/{id}/tips`.
- **Devolver una propina:** se anula (`ERROR_DE_CARGA` o `PEDIDO_DEL_USUARIO`), no hay `DEVOLUCION` de propina.
- **Medio sin `for_income`** no sirve para una propina (mismo guarda que un cobro).
- **Anular un cobro en un job `RETIRADO`:** queda deuda derivada, aparece en `GET /cash/debts`; el job no se reabre.
- **Dos clientes con el mismo teléfono** al editar: 409 `PHONE_TAKEN`; no se fusionan (D7-6).
- **Cliente sin teléfono** (agenda interna): se encuentra por nombre o patente, nunca por teléfono vacío.
- **Patente anónima** (`SIN000` → `NULL`, F6 §12.6): no aparece en la búsqueda por patente.

---

## 8. Construcción (T2) — un dueño por carpeta

```
7.0 contrato (docs) → 7.1 backend caja + migración 0012 ‖ 7.2 backend clientes (sin migración)
                    → 7.3 frontend caja ‖ 7.4 frontend clientes
```

| PR | Agente | Dueño de |
|---|---|---|
| 7.1 | Backend-pagos | `api/v1/{cash,tips}.py`, `application/services/cash_service.py`, `schemas/cash.py`, ampliar `job_service.py` y `_payments.py`, migración `0012` |
| 7.2 | Backend-clientes | `api/v1/{customers,vehicles}.py`, `application/services/crm_service.py`, `schemas/crm.py` |
| 7.3 | Frontend-caja | `frontend/src/app/(protected)/caja/`, `features/caja/`, el diálogo de cobro de `features/operacion/` |
| 7.4 | Frontend-clientes | `frontend/src/app/(protected)/clientes/`, `features/clientes/` |

7.1 y 7.2 tocan archivos disjuntos y salen de `main` en paralelo (solo 7.1 hace migración, así que no hay
choque de `down_revision`). 7.3 y 7.4 salen de `main` **después de mergear 7.1 y 7.2**, para generar los tipos
del OpenAPI ya definitivos. Un solo agente por carpeta.

## 9. T3 y T3b

- **T3** (tester **distinto** del implementador): *Tester-contable* con datos generados (un día completo
  aleatorio con semilla fija: caja = suma manual al centavo; M3, M5, M7), propina con medio distinto del
  servicio, anulaciones cruzadas, reenvío a mitad de `charge-and-deliver`, concurrencia real en Postgres
  (M10), borde de medianoche (M8); *Revisor-adversarial*: redondeo, propina colándose en `net_paid`, 500 en
  filtros, fugas entre negocios, comodines en la búsqueda, y que el CSV no filtre PII a quien no tiene
  `REPORTES_VER`. **1 ronda de verificación y 1 de arreglos**, declaradas de antemano.
- **T3b:** `/code-review high` por PR; 1 ronda de revisión y 1 de arreglos. Es compuerta: ningún hallazgo
  llega abierto al checkpoint sin resolver o diferir con motivo escrito.
- Merge: squash a `main`, **sin `--delete-branch`** en PRs apilados; staging se despliega en cada merge.
  `gh pr merge` solo cuando el dueño lo pida explícito.

## 10. PII y secretos

Datos sintéticos (`@example.com`, teléfonos `+54 9 351 000-xxxx`, patentes `ZZ0xxZZ`); nunca copiar PII real
del spec. La patente va en el scrubbing de Sentry (`_PATENTE_VALUE_RE`) y no se loguea; el teléfono tampoco.
En la bolsa de propinas la patente va enmascarada. Sin secretos en el repo.

## 11. Aceptación

| # | Criterio |
|---|---|
| A1 | `POST /jobs/{id}/tips` crea una propina con su medio y su comisión; **no cambia** total, saldo, `paid_cents`, estado ni `JOB_SETTLED` del job (M4), tampoco la anulación de una propina. |
| A2 | `POST /jobs/{id}/charge-and-deliver` cobra el saldo exacto, la propina opcional y retira en una transacción; reenviarlo no duplica nada (M1, M2). |
| A3 | Una propina con transferencia sobre un servicio en efectivo: cada medio paga **su** comisión y ambos entran a la caja de **su** medio (M5). |
| A4 | `GET /cash/day` devuelve facturado, cobrado, pendiente, comisiones, propinas y caja por medio, iguales **al centavo** a la suma de `GET /cash/movements` del mismo día (M3, M7). |
| A5 | El día se corta en la zona del negocio; un cobro a las 23:59 y otro a las 00:01 locales caen en días distintos (M8). |
| A6 | Anular un cobro o una propina lo saca de caja, de la bolsa y de los reportes; el job no se reabre (M6). |
| A7 | `GET /cash/tips` devuelve la bolsa del período con el neto por medio; `GET /cash/debts` lista el "debe". |
| A8 | Un cierre de caja guarda lo esperado al cerrar y la diferencia; un cobro posterior no lo reescribe; un segundo cierre vivo del mismo día y medio es 409 (M11). |
| A9 | Buscar por patente (cualquier formato) y por teléfono (con o sin `+54 9`) encuentra al cliente; un comodín `%` no devuelve a todos. |
| A10 | La ficha trae vehículos, lavados cobrados, facturado, última visita y deuda, derivados al leer; un cliente sin jobs devuelve ceros, no error. |
| A11 | Corregir una patente no cambia el `id` del vehículo; una patente repetida es 409 `PLATE_TAKEN`; un teléfono repetido es 409 `PHONE_TAKEN`. |
| A12 | Cada ruta nueva exige su permiso y pasa los tests de aislamiento (404 a otro negocio). |
| A13 | Todo importe es entero en centavos, en la base, la API y los CSV; `grep` de `float` en caja y reportes da vacío. |
| A14 | `make check`, `make test-cov` (≥ 80 %), `make test-pg`, `make openapi-check` y `npm run build` en verde. |

## 12. Checkpoint manual (T4)

Cargás un **día completo** de lavados: uno con propina por transferencia y el servicio en efectivo, uno con
seña, uno que queda debiendo, uno anulado y uno de ayer cargado en retrospectiva. El total de **caja** por medio,
lo **facturado**, el **debe** y la **bolsa de propinas** coinciden con tu suma manual; cerrás la caja de
efectivo y la diferencia es la que esperás. Buscás un cliente por patente y por teléfono, y su ficha muestra el
historial.

## 13. Fuera de la Fase 7

- **Fidelidad, tarjeta de sellos y avisos por WhatsApp:** F7C. **Gastos, retiros, empleados, dashboard de
  resultado operativo:** F7B.
- Comisiones automáticas por lavado, liquidaciones, productividad por empleado, analytics (fuera de la entrega).
- Integración con Mercado Pago y comisión real de devoluciones (pregunta 12 de F3).
- Fusión de clientes duplicados, baja de clientes, importación masiva, etiquetas y segmentos.
- Facturación electrónica / comprobantes fiscales.
- Reparto de la bolsa de propinas por empleado (F7B lo registra como pago a empleados).

---

## 14. Adenda del PR 7.1 (backend de caja) — decisiones al construir

Lo que el contrato dejó abierto o contradecía el código, resuelto con lo conservador. Nada de esto
cambia las decisiones del dueño (§0).

**14.1 Base.** La migración `0012_caja_f7` suma `PROPINA` a `payment_kind` y a `cash_movement_kind`, el
CHECK `ck_payments_propina_con_job` (con `kind::text`, para no usar el valor nuevo del enum en la misma
transacción que lo agrega) y la tabla `cash_closings`. Sin relleno, así que la subida no necesita
`NO FORCE`; la bajada **corta** si hay propinas o cierres vivos. Postgres no puede quitar un valor de un
enum: `PROPINA` queda en los tipos (inofensivo sin filas). `cash_closings` no declara `UNIQUE (tenant_id, id)`
porque ninguna tabla la apunta (`alembic check` lo habría marcado).

**14.2 M4 tenía un segundo hueco.** El PR 7.0 cerró `PaymentRepository.list_for_job`, pero
`DayRepository.job_payments` (la agenda del día, F6) también alimenta `net_paid` y no filtraba por tipo:
con la primera propina real, `GET /agenda/day` habría dado 500. 7.1 lo filtra igual con
`SERVICE_PAYMENT_KINDS`, `PROPINA` pasa a `NON_SERVICE_PAYMENT_KINDS`, y el detalle del job trae las
propinas aparte (`JobResponse.tips`, anuladas incluidas con `voided`). Un test recorre la agenda con una
propina cargada.

**14.3 La propina deja rastro en la línea de tiempo sin evento nuevo.** Registrarla emite
`PAYMENT_RECORDED` con `metadata.kind = "PROPINA"` (no hay un tipo de evento nuevo: evita tocar el enum
`job_event_type`); anularla emite `PAYMENT_VOIDED`. Ninguna de las dos encadena `JOB_SETTLED`. La clave de
una propina y la de un saldo no se mezclan: reusar una por la otra es 409 `CONFLICT`.

**14.4 "Cobrar y entregar" vale desde `FINALIZADO` y desde `COBRADO`** (§3.1 decía solo `FINALIZADO`): un job
cuya seña cubrió todo el precio se settea al terminar y queda `COBRADO`, y §7 pide que ese caso cobre 0, deje
la propina y retire. Las claves derivadas son `:saldo`, `:tip` y `:pickup`; el reenvío se detecta por el
evento `:pickup`. Un saldo a favor no se entrega (422): primero se devuelve.

**14.5 Resumen del día.** Lo cobrado, las propinas, las comisiones y la caja salen de **una sola consulta**
sobre `cash_movements ⟕ payments` (la base del libro), agrupada por medio, tipo de pago y dirección (M3). El
"pendiente" y los deudores se calculan en SQL con la misma regla que el saldo del job (solo pagos del
servicio, la devolución resta). `GET /cash/debts` usa el envelope único de ADR-0006; el total del "debe"
viaja en `GET /cash/day` (`pending_cents`, `debtors`), no en la página.

**14.6 CSV.** `text/csv; charset=utf-8` con BOM (Excel lee bien las tildes), `X-Truncated: true|false` y
`Content-Disposition`. El importe en pesos lleva coma decimal (va entre comillas); toda etiqueta que arranque
con `=`, `+`, `-`, `@` o tabulación se antepone con `'` (inyección de fórmulas al abrirlo en una planilla).

**14.7 Cierres.** `Idempotency-Key` obligatoria. Reenviar el mismo cierre (misma clave, mismo día y medio)
devuelve el existente; la misma clave para otro día u otro medio es 409 `CONFLICT`. Un segundo cierre vivo del
mismo día y medio es 409 `CLOSING_EXISTS` (código nuevo del catálogo). Anular exige motivo, que se anota en
`notes`; anular dos veces no cambia nada.

**14.8 Qué queda para T3 (tester distinto del implementador).** La concurrencia real en Postgres de dos
"cobrar y entregar" simultáneos (M10) y los casos adversariales del libro y el CSV con volumen. 7.1 prueba
la lógica, los permisos, el aislamiento entre negocios (repositorios y servicios, con RLS en Postgres) y la
migración.

**14.9 Revisión de código (`/code-review high`, 1 ronda + 1 de arreglos).**
Arreglados: **(importante)** el reenvío de un cierre en carrera —dos pedidos con la misma clave en
vuelo— daba 409 `CLOSING_EXISTS` o 500 aunque el cierre propio ya estaba guardado; ahora, ante un choque,
se relee por clave y el perdedor recibe el cierre ganador. Un reenvío con otros importes, o de un cierre ya
anulado, es 409 `CONFLICT` (no devuelve el cierre viejo). `close` exige un medio vivo (uno dado de baja es
404). El motivo de la anulación ya no pasa el largo de las notas (se recorta la nota, no el motivo). El
cierre sintético del seed ahora cuadra con lo esperado (no muestra un faltante falso).
**El "debe" se separa en mostrador y mora.** El "debe" sigue contando los `FINALIZADO` con saldo > 0
(contrato de la F6 §5 y D7-5), pero mezclaba un cliente que todavía no pasó por el mostrador con uno que se
fue debiendo. `GET /cash/day` suma `arrears_cents` y `arrears_debtors` (la **mora**: `COBRADO`/`RETIRADO` con
saldo, o sea retirado debiendo o cobrado con un cobro anulado) y cada renglón de `GET /cash/debts` trae su
`status` (`FINALIZADO` = en el mostrador). `pending_cents` y `debtors` no cambian de significado.

---

### 14.10 Revisión de código del PR 7.3 (frontend de caja)

Resueltos: error del CSV legible aunque el cuerpo llegue como Blob; descarga del CSV compatible con
Safari/iOS; la pantalla sigue a la URL cuando cambia por fuera (menú, atrás/adelante); `medio` inválido o
repetido se ignora; el `CONFLICT` del cierre no miente al anular; la pista de la propina ya no es una alerta.

Diferidos con motivo:

- **`router.replace` en cada filtro renderiza `/caja` en el servidor** (la página es un server component
  que lee `searchParams`). Ninguna consulta depende del servidor, pero cambiarlo a `history.replaceState`
  toca el enrutador de Next; se mide en el checkpoint T4 con conexión lenta antes de tocarlo.
- **Un negocio que ya hubiera registrado el slug `caja`** (o `clientes`, `agenda`, `operacion`) quedaría
  tapado por la ruta. Con staging y producción sin negocios reales todavía no hay datos que migrar; se
  revisa con una consulta antes del go-live (F8).

## 15. Adenda del PR 7.2 (backend de clientes y vehículos) — decisiones al construir

Lo que el contrato dejó abierto o contradecía el código, resuelto con lo conservador. Nada de esto
cambia las decisiones del dueño (§0). Sin migración: `customers`, `vehicles` y `customer_vehicles`
ya existían.

**15.1 "Lavado cobrado" exige saldo ≤ 0 también en `COBRADO` (§5.4).** El contrato lo decía
asimétrico ("`COBRADO`, o `RETIRADO` con saldo ≤ 0") y a la vez que anular un cobro saca al job de la
definición sin reabrirlo. Un `COBRADO` al que le anularon el cobro (adenda C3 de la F3) conserva el
estado y debe plata: no es un lavado cobrado. La definición queda una sola, **job vivo en `COBRADO` o
`RETIRADO` con saldo derivado ≤ 0**, y F7C la reusa para los sellos. La deuda de ese job aparece en la
ficha. El saldo sale solo de los pagos del servicio (M4): una propina no mueve lavados, facturado ni
deuda.

**15.2 Búsqueda (§5.5).** Se aplican las tres condiciones en OR sobre clientes **vivos**:
nombre sin tildes ni mayúsculas (plegado en SQL con `replace` antes de `lower`, que en SQLite es solo
ASCII), teléfono (el E.164 exacto si el texto normaliza, o sufijo desde 6 dígitos sobre `phone_e164`) y
patente (exacta, o por prefijo desde 3 caracteres, solo de autos con vínculo vigente: un auto sin
cliente no trae a nadie). El `%` y el `_` del usuario se escapan (`autoescape`). Un texto de más de 10
caracteres (un teléfono, un nombre largo) no puede ser una patente: se descarta esa condición en vez de
fallar. Sin texto, lista todos por nombre.

**15.3 Hallazgo al construir.** `normalize_plate` levanta `InvalidPlateError` con más de 10 caracteres,
y buscar por `+54 9 351 000-0001` la dejaba escapar. Lo cazó el test de búsqueda por teléfono; ahora la
búsqueda lo trata como "no es patente".

**15.4 Corregir un auto valida todo antes de asignar nada.** Una corrección rechazada (patente repetida,
modelo de otra marca, texto de más de 40 caracteres) no deja el vehículo a medio modificar en la sesión.
Que el modelo sea de la marca lo valida la aplicación (la FK compuesta no puede, F4.4). `null` en marca,
modelo, color, tamaño o patente limpia el dato (sin patente, el auto queda anónimo).

**15.5 Códigos de error.** Se suman `PHONE_TAKEN` y `PLATE_TAKEN` al catálogo (409). Un teléfono que no
es un móvil argentino válido es 422 `INVALID_PHONE` (el existente del turnero): **una escritura nunca
adivina**, a diferencia de `resolve_by_phone` que guarda lo tipeado en `phone_raw`. Un cliente o auto
ajeno o inexistente es el mismo 404.

**15.6 Vínculos.** Vincular es idempotente; con `is_primary` deja a los demás como secundarios.
Desvincular cierra la vigencia (`valid_to`) y el auto sigue existiendo; sin vínculo vigente, 404.

**15.7 CSV de clientes.** `REPORTES_VER`, con BOM, `X-Truncated` y el mismo escape de fórmulas que el
de caja. Columnas: nombre, teléfono, email, patentes, lavados, facturado (centavos y pesos con coma),
última visita y deuda.

**15.8 Diferido, con motivo.** La subconsulta de "pagado por job" está duplicada entre `CashRepository`
(7.1) y `CrmRepository` (7.2): los dos PR salen en paralelo de `main` y no pueden depender uno del otro.
Se unifica en un refactor chico después de mergear los dos. Los casos adversariales (volumen, búsqueda con
miles de clientes) son de T3.

**15.9 Revisión de código (`/code-review high`, 1 ronda + 1 de arreglos).** Arreglados, todos con test:
**(importante)** buscar por nombre fallaba con puntuación o espacios repetidos (`López-García`,
`Transporte S.A.`, `Ana  María`): la consulta se plegaba con `normalize` y la columna no. Ahora la búsqueda
es por **palabras** (cada una tiene que estar en el nombre, en cualquier orden) y la columna también
ignora apóstrofos, guiones y puntos (`obrien` encuentra a `O'Brien`). **(importante)** `PATCH /vehicles`
ignoraba `vehicle_size_id: null`: ahora limpia el tamaño habitual, como marca, modelo y color.
**(importante)** el CSV de clientes escapaba nombre y email pero no la columna de patentes, y la patente
guarda lo tipeado (llega por la reserva pública): ahora también pasa por el escape de fórmulas.
**(menor)** `GET /vehicles/lookup` con más de 10 caracteres es 404 (no es una patente), no 422, igual que la
búsqueda (§15.3); con más de 20, 422 por el largo del parámetro.

### 15.10 Ronda T3 (tester independiente)

Tres hallazgos, resueltos en la ronda de arreglos:

- **`PATCH` concurrente de teléfono o patente daba 500** en vez de 409: las asignaciones se hacían antes de
  entrar a `guarded_savepoint` y el flush de `begin_nested()` emitía el UPDATE fuera de la guarda. Ahora
  se valida todo antes y se asigna dentro del savepoint.
- **Varios vehículos "principal" en una carrera:** `link_vehicle` toma la fila del cliente como lock.
- **`0351 15 123-4567` no encontraba a `+54 9 351 123-4567` (§5.5):** la búsqueda quita el `15` local
  (área de 2 a 4 cifras) y compara el abonado.

Riesgo anotado, sin acción: la búsqueda es un seq scan acotado por negocio (40 a 50 ms con 20.000
clientes); si escala, `pg_trgm`. Las propinas en las estadísticas de clientes se re-prueban con 7.1 ya
en `main` (los tests T3 de clientes cubren el resto).

## 16. Cierre de la fase (2026-12-02)

Estado: 7.1 a 7.5 mergeados (#37 a #42), más #43 (patente en mayúsculas, migración 0013, hallazgo del T4) y
#45 (la línea de tiempo distingue «Propina registrada» de «Cobro registrado»); `make test-pg` completo: 994
verdes. **Checkpoint T4 en staging el 2026-12-02:** un turno cobrado con propina cuadra con el libro, cierre de
efectivo con faltante y su anulación, y búsqueda de clientes por patente y teléfono, todo OK. **Quedan sin
probar «Principal» y «Corregir» de la ficha del cliente**; la fase se da por cerrada cuando esas dos pasen.

- **Paginación:** el contrato (§5, §6) dice `page=` en el libro, las deudas, la búsqueda de clientes y el
  historial. Lo construido usa **`limit` y `offset`** (así lo generan `openapi.json` y los tipos del
  frontend). Vale lo construido; el contrato queda corregido acá.
- **Vehículos:** la ficha del cliente vincula un auto que **ya existe** (`POST /customers/{id}/vehicles`
  con `vehicle_id`, buscándolo por patente en `GET /vehicles/lookup`) y, desde el PR 7.5, también **da de
  alta uno nuevo** (`POST /customers/{id}/vehicles/new`: patente obligatoria; tamaño, marca y modelo y
  color opcionales; lo crea y lo vincula en el mismo paso). Una patente que ya existe es 409
  `PLATE_TAKEN`: no se reutiliza en silencio (sería quedarse con el auto de otro cliente) y la pantalla
  manda a buscarlo y vincularlo. Pide `CLIENTES_EDITAR`.
- **Umbral del test de volumen** (`test_t3_caja_volumen_pg.py`): 15 s para el resumen del día y para el
  CSV; el runner de CI es unas dos veces más lento que un portátil.
- **Intermitencia vista una vez en CI:** `test_una_patente_larga_es_422_y_una_vacia_no_crea_vehiculo`
  devolvió 500 y pasó al reintentar sin cambios; si reaparece, se investiga.
