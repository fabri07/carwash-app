# Contrato — Fase 7B: costos mínimos (gastos, retiros, empleados y resultado)

**Fecha:** 2026-12-02 · **Tiempo:** T1. Se congela al entrar a T2 de cada PR; cambiarlo después es reabrir
la fase con el dueño.

**Objetivo:** que el negocio cargue lo que sale (gastos, retiros del dueño, pagos a empleados) sin salir de la
app y vea el **resultado operativo** y el **dinero disponible** del período. Existe para cerrar una sola
brecha: sin esto el negocio beta lleva los costos en otra planilla y el MVP no se puede declarar terminado.

**Invariante madre:** *los retiros del dueño nunca cambian el resultado operativo.* Confundir caja con
rentabilidad es exactamente lo que hacen los sistemas para comercios chicos.

```
ingresos − comisiones − gastos − pagos a empleados = resultado operativo
resultado operativo − retiros del dueño            = dinero disponible
```

**Fuentes:** `docs/ROADMAP.md` (Fase 7B), `docs/adr/FASE-7-CONTRATO.md` (§4 invariantes del dinero, §5.1
definiciones de caja, D7-7 bolsa de propinas), `docs/adr/FASE-3-CONTRATO.md` (§1.5 `cash_movements`,
`payment_methods.for_expense`).

> **Lo que ya existe y no se rehace.** El libro `cash_movements` (con `direction = SALIDA` y
> `CashMovementKind` "extensible por migración"), `payment_methods.for_expense`, el permiso
> `GASTOS_REGISTRAR`, `CashService` con las definiciones del día y la bolsa de propinas, `VoidableMixin`, el
> patrón de idempotencia por `Idempotency-Key` y los cierres de caja. **Lo que falta:** las cuatro tablas, las
> rutas, el cálculo del resultado y las pantallas.

---

## 0. Decisiones

Por defecto; el dueño las puede cambiar antes de T2.

| # | Decisión |
|---|---|
| D7B-1 | **Todo lo que sale pasa por el libro de caja.** Un gasto, un retiro y un pago a empleado (ya pagado) crean un `cash_movements` `SALIDA` en el medio de pago elegido. Así la caja por medio y el arqueo de F7 siguen cuadrando sin tocar su lógica. `CashMovementKind` suma `GASTO`, `RETIRO` y `PAGO_EMPLEADO`. |
| D7B-2 | **Los egresos no pagan comisión.** La comisión es del medio por *cobrar*; un gasto o retiro por transferencia no la genera. |
| D7B-3 | **Base caja, no devengado.** El resultado cuenta lo que **entró y salió** en el período, igual que la caja de F7: *ingresos* = cobrado (señas + saldos − devoluciones) **+ propinas**. Lo facturado se muestra aparte como informativo. Las propinas entran como ingreso porque su reparto sale como pago a empleados (D7B-6): suben y bajan juntas. |
| D7B-4 | **Gastos: categoría de texto libre** (1 a 40 caracteres) con las ya usadas como sugerencia en la pantalla; no hay tabla de categorías. Un medio solo sirve si `for_expense = true` (si no, 422). |
| D7B-5 | **Un empleado no es un usuario.** `employees` es el **personal que cobra** (con o sin cuenta): lista plana con nombre y un `user_id` opcional, vínculo manual y sin sincronización con el equipo con login de F4 (D4-2). No hay inicio de sesión ni permisos ligados a esta tabla. **No tiene columna `status`** (ADR-0003): dar de baja a un empleado es `void_reason = DESACTIVADO`, y no anula sus pagos. La pantalla se rotula «Personal». |
| D7B-6 | **El reparto de la bolsa de propinas es un pago a empleado** con `is_tip_share = true`. La bolsa (F7) pasa a mostrar *repartido* y *sin repartir*; nunca se reparte automático. |
| D7B-7 | **Pago a empleado: PENDIENTE o PAGADO.** `PENDIENTE` es solo un compromiso: no toca la caja ni el resultado (base caja). Al pasar a `PAGADO` se elige el medio y recién ahí sale plata. Modalidad (`POR_HORA`, `POR_DIA`, `PORCENTAJE_POR_VEHICULO`) es **informativa**: el importe se carga a mano, no se calcula (fuera de la entrega, ROADMAP). |
| D7B-8 | **Permisos sin migración de perfiles.** Gastos: `GASTOS_REGISTRAR`. Resumen de resultado: `REPORTES_VER`. Retiros, empleados y pagos a empleados: **solo el dueño** (no hay permiso nuevo). Sin permiso la respuesta es **403** (F4 Y11: permiso faltante → 403, recurso de otro negocio → 404); la pantalla nunca muestra un error, muestra la pantalla «No tenés acceso…» del `Guard` (§6). El Encargado ve gastos y resumen (`Encargado ⊇ todo`, F4), pero **no** los retiros ni el dinero disponible: el resumen se los devuelve en `null` (decidido en el code-review de 7B). |
| D7B-9 | **Un retiro mayor al resultado no es error.** El dinero disponible puede ser negativo y se muestra tal cual, en rojo y con un aviso; no se bloquea la carga. |

---

## 1. Base de datos (migración `0015_costos_f7b`)

1. `cash_movement_kind` suma `GASTO`, `RETIRO`, `PAGO_EMPLEADO`. `ALTER TYPE … ADD VALUE` no se usa en la
   misma transacción: la migración no inserta movimientos.
2. Tablas planas, todas con `TenantScopedModel`, `VoidableMixin`, RLS `ENABLE` + `FORCE` y
   `GRANT SELECT, INSERT, UPDATE` a `carwash_app`; importes en `BIGINT` centavos con `CHECK > 0`:
   - `expenses`: `expense_date` (fecha local), `category`, `description`, `amount_cents`,
     `payment_method_id` (FK compuesta), `actor_user_id`, `idempotency_key`, `notes`.
   - `withdrawals`: `withdrawal_date`, `amount_cents`, `concept` (el motivo del retiro; no se llama `reason` para no
     confundirlo con `void_reason`), `payment_method_id`, `actor_user_id`, `idempotency_key`, `notes`.
   - `employees`: `name`, `user_id` nullable (FK compuesta a `users`), `notes`. Sin `status`: la baja es
     `DESACTIVADO` (ADR-0003). `UNIQUE` vivo por `(tenant_id, lower(name))`, índice por expresión
     armado a mano (`unique_alive` no lo soporta).
   - `staff_payments`: `employee_id`, `amount_cents`, `period_from`, `period_to` (`period_to >=
     period_from`), `modality`, `status` (`PENDIENTE`/`PAGADO`: estado de flujo, no de existencia), `is_tip_share`, `paid_at` y `payment_method_id` (los dos
     `NOT NULL` si y solo si `status = PAGADO`), `notes`, `actor_user_id`, `idempotency_key`.
3. `cash_movements` suma tres columnas nulas (`expense_id`, `withdrawal_id`, `staff_payment_id` —no
   `employee_payment_id`: el nombre de la FK pasaría de 63 caracteres; por lo mismo las tablas son `withdrawals` y `staff_payments`—, FK compuestas, `unique_alive` cada
   una) y un `CHECK` (con `kind::text` y `pg_check`, como la 0012) de que **exactamente una** de ellas o `payment_id` está
   cargada cuando `kind` es de egreso. Así cada movimiento sabe de qué nace y no hay huérfanos.
4. **Guarda de slugs:** corta si un negocio vivo ya usa `gastos`, `empleados` o `resumen` (patrón de la 0010).
5. `test_migracion_0015_pg.py`. La subida es idempotente; la bajada **corta** si hay egresos vivos (no se
   pierde plata en silencio) y, sin ellos, borra los movimientos anulados de los tres tipos nuevos para poder volver a subir. Sin relleno: no necesita `NO FORCE`.

---

## 2. Endpoints (prefijo `/v1`)

Todos devuelven importes en **centavos enteros**; el alta lleva `Idempotency-Key` y reenviarla devuelve el
mismo registro sin efectos (como M1 de F7). Recurso ajeno es **404, nunca 403**. Anular guarda `void_reason = ERROR_DE_CARGA` y agrega el motivo a `notes` como `[anulado: …]`, igual que `CashService.void_closing` (F7).
Paginación `limit`/`offset` (como F7 §16).

| Ruta | Qué hace | Permiso |
|---|---|---|
| `POST /expenses`, `GET /expenses?from=&to=&category=`, `POST /expenses/{id}/void` | Gastos. El alta crea su movimiento `SALIDA`; anular anula el movimiento. | `GASTOS_REGISTRAR` |
| `GET /expenses/categories` | Categorías ya usadas (sugerencias), como `PaginatedResponse` de `{category, uses}` (ADR-0006). | `GASTOS_REGISTRAR` |
| `POST /withdrawals`, `GET /withdrawals`, `POST /withdrawals/{id}/void` | Retiros del dueño. | dueño |
| `POST /employees`, `GET /employees`, `PATCH /employees/{id}`, `POST /employees/{id}/deactivate` | Alta, listado, edición del nombre y baja (`DESACTIVADO`). | dueño |
| `POST /employee-payments`, `GET /employee-payments?employee_id=&status=`, `POST /employee-payments/{id}/pay`, `POST /employee-payments/{id}/void` | Pagos a empleados. `pay` pide medio y fecha y crea el movimiento. | dueño |
| `GET /cash/result?from=&to=` | Resultado operativo y dinero disponible del período (§3). Quien lo ve sin ser dueño recibe `withdrawals_cents` y `available_cents` en `null` (y el CSV sin esas filas): los retiros son del dueño. | `REPORTES_VER` |
| `GET /cash/tips` (existente) | Suma `distributed_cents` (reparto vivo, pendiente o pagado, de períodos que se pisan: la misma definición que el tope R8) y `undistributed_cents` (neto − repartido, nunca negativo) (D7B-6). | `CAJA_VER` |
| `GET /expenses/export.csv`, `GET /cash/result/export.csv` | CSV con BOM, `X-Truncated` y el escape de fórmulas de F7. | `GASTOS_REGISTRAR` / `REPORTES_VER` |

---

## 3. La fórmula (una sola vez, en `application/services/result_service.py`)

Período = rango de fechas **locales** del negocio, ambos extremos incluidos; el máximo es 366 días, con su propio tope: el de 93 días de `CashService._bounds` y de `GET /cash/movements` no se reutiliza (R3 se prueba dentro de 93).

| Concepto | Definición |
|---|---|
| **Ingresos** | Cobrado + propinas del período, tal como las define `CashService` (F7 §5.1). No se vuelve a calcular: se **reusa** la misma consulta. |
| **Comisiones** | Las de `CashService` (F7 §5.1, D7-4: las de `DEVOLUCION` quedan fuera). |
| **Gastos** | Σ `expenses` vivos con `expense_date` en el período. |
| **Pagos a empleados** | Σ `staff_payments` vivos `PAGADO` con `paid_at` en el período (fecha local). Incluye los de reparto de propina. |
| **Resultado operativo** | Ingresos − comisiones − gastos − pagos a empleados. |
| **Retiros** | Σ `withdrawals` vivos con `withdrawal_date` en el período. **Nunca** entran al resultado. |
| **Dinero disponible** | Resultado operativo − retiros. |
| **Informativos** | Facturado (F7 §5.1), pagos a empleados `PENDIENTE`, y el desglose de gastos por categoría. |

La respuesta trae cada componente por separado, para que la pantalla muestre la cuenta, no solo el total.

---

## 4. Invariantes (los prueba el Tester-contable en T3)

| # | Invariante |
|---|---|
| R1 | **Los retiros no alteran el resultado.** Para cualquier período y cualquier retiro, `result` es el mismo con y sin retiros. |
| R2 | **Todo egreso vivo tiene exactamente un movimiento de caja vivo**, y anular el egreso anula su movimiento. Ningún `PENDIENTE` tiene movimiento. |
| R3 | **La caja cuadra:** Σ caja por medio del día (F7 A4) incluye las salidas de egresos y sigue igual, al centavo, a la suma de `GET /cash/movements`. |
| R4 | **El resultado cuadra con el libro:** ingresos − comisiones − (Σ movimientos `GASTO` + `PAGO_EMPLEADO` vivos del período) = resultado. |
| R5 | **Nunca se duplica:** el mismo `Idempotency-Key` devuelve el mismo registro; con otro cuerpo, 409 `CONFLICT`. |
| R6 | **Anular no borra:** el registro y su motivo quedan; solo dejan de contar. |
| R7 | **Ningún `float`:** `grep` en costos y resultado da vacío; los CSV también van en centavos. |
| R8 | **El reparto de propinas no rompe la bolsa:** repartido + sin repartir = bolsa; repartir más que la bolsa neta es 422 `TIP_POOL_EXCEEDED`, con `available_cents` (lo que queda). Cuenta el reparto vivo (pendiente o pagado) de períodos que se pisan, así que puede rechazar uno legítimo si dos períodos se tocan; se serializa por negocio (`pg_advisory_xact_lock`) para que dos pedidos en vuelo no pasen los dos. |

---

## 5. Casos borde

- **Período sin movimientos:** todo en 0, nunca error ni `null` en un importe.
- **Retiro mayor al resultado:** dinero disponible negativo (D7B-9), con aviso, no error.
- **Medio no apto** (`for_expense = false` o dado de baja): 422 `PAYMENT_METHOD_NOT_FOR_EXPENSE`.
- **Importe 0, negativo o con decimales** (`"20.000"` ya no pasa por un parser que lo lea como 20): 422 y el
  mensaje explica el formato. Nada de `parseMoney_`.
- **Fecha futura** (más de 1 día adelante, por la zona del negocio): 422. Fechas pasadas se aceptan: es carga
  retrospectiva.
- **Período invertido o de más de 366 días:** 422.
- **Pagar dos veces el mismo pago a empleado:** 409 (el segundo `pay` no suma). Anular un `PAGADO` lo saca del
  resultado y de la caja.
- **Empleado dado de baja (`DESACTIVADO`):** no admite pagos nuevos; los viejos se siguen viendo.
- **Fecha de un egreso:** el movimiento de caja lleva `occurred_at` = ahora si la fecha es hoy y, si no, las **12:00 locales** de esa fecha, para que la caja (por instante) y el resultado (por fecha) caigan en el mismo día.
- **Reparto de propinas (R8):** se valida contra el **neto** de la bolsa (`net_cents`), no contra la bruta.
- **Medianoche UTC vs. Córdoba:** el día se corta siempre en la zona del negocio (los tests no usan la hora
  UTC de pared).
- **Descripciones y categorías con `=`, `+`, `-`, `@` al principio:** se escapan en el CSV.

---

## 6. Frontend (`app/(protected)/{gastos,empleados,resumen}/`)

- **`/gastos`:** lista del mes con filtro por categoría, alta de **dos toques** (importe, categoría —con
  sugerencias—, medio), anular con motivo, CSV. También el alta de retiros (solo dueño) en una pestaña.
- **`/empleados` (rótulo «Personal»):** lista de personal, con una línea que aclara que no es el equipo con login, alta de pagos (modalidad, período, importe), botón "Marcar pagado",
  y el reparto de la bolsa de propinas con lo que queda sin repartir.
- **`/resumen`:** la cuenta del período en el orden de la fórmula (ingresos → resultado → retiros →
  disponible), con el desglose de gastos por categoría y los informativos. Negativos en rojo con texto, no
  solo color.
- Cola offline solo para el **alta de gastos** (kind `gastos.alta`, con la misma `Idempotency-Key`); retiros
  y pagos exigen conexión. El handler va en un hook montado en el layout `(protected)`: el flush solo corre
  handlers de la pantalla montada y el gasto debe vaciarse desde cualquier pantalla.
- Cada pantalla va envuelta en el `Guard` existente (variante `ownerOnly` para `/empleados`) con el texto de
  la app. Sin ningún medio con `for_expense`, `/gastos` muestra un estado vacío con enlace a Configuración →
  Medios de pago (el medio nace con `for_expense = false`; no se toca el onboarding de F4).
- Slugs reservados: `gastos`, `empleados` y `resumen` se suman **ya** a `domain/slug.py` y
  `frontend/src/lib/reservedSlugs.ts` (los tests meta recorren las carpetas); la guarda de la 0015 cubre
  a los negocios existentes.
- Los tipos salen de `openapi-typescript`; el frontend no adivina nada.

---

## 7. Construcción (T2) — un dueño por carpeta

| PR | Alcance | Dueño de |
|---|---|---|
| **7B.1** backend | migración `0015`, modelos, repos, servicios, rutas, `GET /cash/result`, bolsa de propinas con reparto, CSV, tests de aceptación | `backend/` |
| **7B.2** frontend | `/gastos`, `/empleados`, `/resumen`, cola offline del alta de gasto, tipos regenerados | `frontend/` |

Los PR salen en orden (7B.2 necesita el `openapi.json` de 7B.1). `make openapi-check` y `make test-pg`
tienen que estar en verde antes de cada merge.

---

## 8. T3 y T3b

- **Tester-contable** (agente distinto del implementador): período con datos generados donde el resultado a
  mano es conocido; R1 a R8; retiro mayor al resultado; el mismo día visto desde caja y desde resultado.
- **Revisor-adversarial:** concurrencia (dos `pay` simultáneos, dos altas con la misma clave), anulaciones
  encadenadas, redondeo en comisiones de ingresos, una carga a medianoche y aislamiento entre negocios
  (los tres métodos nuevos en `tests/security/_intentos_servicios.py`; la tabla ruta → permiso se congela en
  `tests/meta/test_permisos_costos.py`).
- **`/code-review`** es compuerta: ningún hallazgo llega abierto al checkpoint sin resolver o diferir con
  motivo escrito.

---

## 9. PII y secretos

Las descripciones y los motivos son texto libre: no entran a los logs ni a Sentry. El nombre del empleado es
PII: va en el scrubbing y no se imprime en los CSV de resumen (solo en el de pagos, con `REPORTES_VER`).

---

## 10. Aceptación

| # | Criterio |
|---|---|
| A1 | Un gasto en efectivo baja la caja de efectivo del día y aparece en `GET /cash/movements` como `SALIDA`/`GASTO`. |
| A2 | Anular un gasto devuelve la caja y el resultado a como estaban; el gasto sigue visible con su motivo. |
| A3 | Un retiro baja el dinero disponible y **no** cambia el resultado (R1). |
| A4 | Un pago `PENDIENTE` no mueve caja ni resultado; al marcarlo pagado, sí, una sola vez. |
| A5 | `GET /cash/result` de un período con datos conocidos devuelve cada componente al centavo. |
| A6 | Repartir propinas actualiza *repartido* y *sin repartir*; pasarse de la bolsa es 422. |
| A7 | Un `STAFF` sin `GASTOS_REGISTRAR` recibe 403 en gastos; sin ser dueño, 403 en retiros, personal y pagos (F4 Y11); en pantalla ve «No tenés acceso…», nunca un error. |
| A8 | Un negocio no ve los gastos, retiros ni empleados de otro (RLS y tests de aislamiento). |
| A9 | Todo importe es entero en centavos en la base, la API y los CSV (R7). |
| A10 | La migración `0015` sube, baja (cortando si hay egresos) y vuelve a subir. |

---

## 11. Checkpoint manual (T4)

Cargás **una semana real** de gastos (uno en efectivo y uno por transferencia), un retiro del dueño y un pago a
un empleado, pasándolo de pendiente a pagado, y repartís una parte de la bolsa de propinas. El **resultado
operativo** y el **dinero disponible** coinciden con tu cálculo a mano; el retiro baja lo disponible pero no
el resultado; la caja de efectivo del día, cerrada con arqueo, da la diferencia que esperás.

---

## 12. Fuera de la Fase 7B

- Comisiones automáticas por lavado, liquidaciones generadas, productividad por empleado, tiempos
  promedio y márgenes por servicio (necesitan datos de uso real que todavía no existen).
- Compras a proveedor y stock (F9). Gastos recurrentes, adjuntar comprobantes, presupuestos.
- Resultado devengado (por facturado) y balance contable; impuestos y facturación electrónica.
- Reparto automático de propinas y asignación por empleado.
- Fidelidad y avisos por WhatsApp: F7C.

---

## 13. Enmiendas por consistencia con fases previas (2026-12-02)

Revisión del contrato contra los ADRs y los contratos de F2 a F7. Lo que cambió respecto del texto original:

- **ADR-0003:** `employees` sin `status`; la baja es `DESACTIVADO`. `staff_payments.status` queda (flujo).
- **Convención de anulación de F7** (`void_closing`): `void_reason` + `[anulado: …]` en `notes`; el retiro usa `concept`.
- **F4 Y11:** sin permiso es 403, no 404.
- **ADR-0006:** `GET /expenses/categories` es una colección paginada.
- **F7 M4 / D7-7:** el reparto de propinas es un `staff_payments`, **no** un `payments`: `PaymentKind` y
  `SERVICE_PAYMENT_KINDS` no cambian.
- **F7 §5.1** queda enmendado (ver ese documento): la caja del día incluye las salidas de egresos.
- Código: tope de 93 días de `_bounds`, nombre de FK de 63 caracteres (`staff_payment_id`), slugs reservados
  bloqueantes, `occurred_at` de los egresos y R8 contra el neto.
