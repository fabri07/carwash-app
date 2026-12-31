# Contrato — Fase 7C: fidelidad configurable, campañas y WhatsApp

**Fecha:** 2026-12-13 · **Tiempo:** T1. Se congela al entrar a T2 de cada PR; cambiarlo después es reabrir
la fase con el dueño.

**Objetivo:** que cada negocio arme sus propias promos, sorteos y campañas, vea cómo responden sus
clientes y les avise por WhatsApp, sin salir de la app. La regla "4 lavados + 1" de Sola es una
configuración posible, no una regla del código.

**Invariante madre:** *un premio se gana una vez, se canjea una vez y se avisa una vez.*

**Fuentes:** `docs/ROADMAP.md` (Fase 7C), `docs/spec/05-decisiones-producto.md` (D-011, D-012),
`docs/adr/FASE-7-CONTRATO.md` (dinero y caja), `docs/adr/FASE-3-CONTRATO.md` (jobs, eventos, pagos).

---

## 0. Decisiones

D7C-1 a D7C-8 las tomó el dueño el 2026-12-13. El resto son por defecto y se pueden cambiar antes de T2.

| # | Decisión |
|---|---|
| D7C-1 | Se gana por **visitas**, por **plata gastada**, por **regalo a mano** o por **sorteo**. |
| D7C-2 | Premios: **servicio gratis**, **% de descuento**, **$ de descuento**, **premio escrito**. Todos tienen código y pueden ser **vale** transferible. La gift card vendida es F9. |
| D7C-3 | **Varias promos activas** a la vez; una tarjeta abierta por cliente y promo. |
| D7C-4 | Editar una promo **no cambia las tarjetas empezadas** ni los premios ya ganados. |
| D7C-5 | Se configura con un formulario de opciones fijas. Sin constructor de reglas. |
| D7C-6 | **Sección Fidelidad** propia, con tablero. |
| D7C-7 | **Sorteo básico** en la F7C. |
| D7C-8 | **Mensajes a grupos** en la F7C. Van en el último PR y pueden correrse después del beta. |
| D7C-9 | Sin permisos nuevos (no migra perfiles). Configurar, regalar, ajustar, sortear y enviar: **dueño**. Canjear: `COBROS_REGISTRAR`. Asignar cliente a un trabajo sin cliente: `JOBS_OPERAR`. Tablero: `REPORTES_VER`; los nombres y la tarjeta en la ficha: `CLIENTES_VER`. |
| D7C-10 | El canje **necesita señal**. |
| D7C-11 | La promo cuenta **desde que se activa**, según `jobs.arrived_at`. Las tarjetas que el negocio ya tenía se cargan con un ajuste de sellos con motivo. |

---

## 1. Reglas

### 1.1 Qué aporta un trabajo

Un trabajo aporta a una promo si cumple todo:

1. estado `COBRADO` o `RETIRADO` y saldo ≤ 0;
2. tiene `customer_id`;
3. `arrived_at` cae dentro de un período activo de la promo;
4. `pagado_que_cuenta > 0`, con
   `pagado_que_cuenta = total × (precio de los ítems que cuentan, sin el regalado) ÷ (base − regalado)`,
   redondeado hacia abajo. `total` ya resta descuento y premio; la propina no entra.

Por visitas aporta **1** (un trabajo, un sello, aunque tenga varios servicios). Por plata aporta
`pagado_que_cuenta`.

### 1.2 Sincronización

Una sola función, `sync_job(job_id)`: calcula lo que el trabajo debería aportar a cada promo, lo compara
con la suma de sus movimientos y agrega la diferencia. Es idempotente y **nunca reconstruye** tarjetas.

- Se llama desde un solo lugar, `JobService._record`, después de `JOB_SETTLED`, `PAYMENT_RECORDED`,
  `PAYMENT_VOIDED`, `JOB_PICKED_UP`, `CUSTOMER_ASSIGNED` y `REWARD_REMOVED`.
- Toma `pg_advisory_xact_lock` por (negocio, cliente): dos trabajos del mismo cliente no abren dos
  tarjetas.
- Corre en un SAVEPOINT propio: si falla, **el cobro se guarda igual**, el error va a Sentry sin PII y
  la ficha del cliente tiene «Recalcular» (dueño), que vuelve a correrla sobre sus trabajos.

### 1.3 Tarjetas

- La tarjeta nace con su primer movimiento, toma la **versión vigente** de la regla y la conserva.
- Vence `card_days` después de ese primer movimiento. Una tarjeta vencida no recibe más.
- Al llegar al umbral se completa y emite el premio. Por plata, el excedente abre la siguiente y puede
  completar más de una.
- **Al descontar:** si una tarjeta completa queda bajo el umbral, toma de la tarjeta siguiente; si no
  alcanza, vuelve a quedar abierta. Su premio se anula si no se usó; si ya se usó, la tarjeta sigue
  completa y queda marcada `revisar`.
- Apagar una promo cierra su período: no suma, los premios valen. Eliminar la anula (ADR-0003,
  `DESACTIVADO`): además sale de la lista y sus tarjetas abiertas quedan descartadas; la pantalla dice
  cuántas antes de confirmar.

- Al volver a sumar, primero se reponen las tarjetas premiadas marcadas `revisar`: corregir un cobro no
  fabrica un premio. Solo repone un trabajo medido con el mismo alcance que la tarjeta; uno de otro
  alcance va a la tarjeta nueva. Una tarjeta vencida no fija la regla con la que se mide un trabajo.
- Un trabajo (o un ajuste a mano) llena como mucho 20 tarjetas por promo; lo que excede no cuenta.
  Quitar o liberar un canje vuelve a revisar su tarjeta.
- Un premio de tarjeta que **el dueño anula a mano** consume la tarjeta: no vuelve a salir aunque se
  corrijan sus cobros. El que anula el sistema al reabrir una tarjeta **revive con el mismo código**
  cuando la tarjeta se vuelve a completar, con el vencimiento contado desde ese día.

### 1.4 Premios y canje

- Estados guardados: `DISPONIBLE`, `CANJEADO`, `ANULADO`. **Vencido** se deriva de `expires_on` (fecha
  local del negocio).
- El premio copia su valor (tipo, importe, servicio, alcance) al nacer.
- Código: mismo alfabeto que `domain/booking_code.py` (`CODE_ALPHABET`, `secrets`), prefijo propio; único
  por negocio.
- Canjear exige: trabajo en `PRESENTE`, `EN_PROCESO` o `FINALIZADO`; premio disponible y no vencido; del
  cliente del trabajo, salvo vale transferible; **un premio vivo por trabajo**; lo ya pagado ≤ total con
  premio (si no, primero se devuelve).
- Descuento: servicio gratis = precio de ese ítem (tiene que estar en el trabajo); % = sobre los ítems
  del alcance; $ = tope en el precio de esos ítems; premio escrito = 0. Sin recargo, nunca bajo cero.
- Si el canje deja saldo 0 en `FINALIZADO`, encadena `JOB_SETTLED`.
- **Quitar el premio:** antes de `COBRADO`, quien puede canjear; después, el dueño con motivo, y queda la
  deuda (como C3). Vuelve a `DISPONIBLE`. **Enmienda 2026-12-23:** un trabajo con total mayor que 0 y
  pagado por completo cuenta como `COBRADO` para esto, aunque el auto siga en el local.
- **Enmienda 2026-12-28:** en un trabajo `COBRADO` o `RETIRADO` con deuda, el dueño (solo él) puede
  volver a canjear, para reponer un premio quitado por error. Sin deuda no se canjea.
- `cancel_for_delay` libera el premio.

### 1.5 Sorteo

Nombre, `from`, `to`, mínimo de visitas y premio. Visita = trabajo que cumple los puntos 1, 2 y 4 de §1.1
(sin promo). Una chance por cliente. Se sortea solo después de `to`, **una vez** (`secrets.choice`);
se guardan los participantes y el ganador, que recibe un premio. Sin participantes: 422.

**Enmienda 2026-12-29 (7C.3):** el día que se sortea tiene que ser posterior a `to`, en hora del negocio.
La visita cuenta si `arrived_at` cae entre `from` y `to`; los clientes eliminados no participan. El premio
puede vencer a los N días del sorteo. Un sorteo no se edita: antes de sortear se puede eliminar
(`DESACTIVADO`, `POST /loyalty/raffles/{id}/delete`); después, no. Anular un cobro más tarde no cambia los
participantes guardados ni el ganador. Todo es del dueño.

**Enmienda 2026-12-30 (T4 de la 7C.3):** quien está en mora no participa, aunque haya juntado las
visitas con trabajos pagos. «Mora» es la de Caja: un trabajo retirado sin pagar, o cobrado al que le
anularon el cobro, de cualquier fecha. Un auto terminado que todavía no se retiró no excluye. Se mira
al listar y al sortear; una deuda posterior no cambia un sorteo ya hecho.

---

## 2. Base de datos

Todas las tablas nuevas: `TenantScopedModel`, RLS `ENABLE` + `FORCE`, FK compuestas con su índice
(`tenant_fk`, `tenant_index`), importes en `BIGINT` centavos.

### Migración `0016_fidelidad_f7c` (PR 7C.1)

- `jobs.reward_discount_cents BIGINT NOT NULL DEFAULT 0` (≥ 0). `total_positivo` pasa a:
  `total > 0 OR (reward_discount_cents > 0 AND total = 0)`.
- `job_event_type` suma `REWARD_APPLIED`, `REWARD_REMOVED`, `CUSTOMER_ASSIGNED` (no usarlos en la misma
  transacción).
- `loyalty_promos` (nombre, `earn_type`), `loyalty_promo_versions` (inmutable: umbral, alcance de
  servicios, `card_days`, `reward_days`, valor del premio), `loyalty_promo_periods`.
- `loyalty_cards` (promo, versión, cliente, `opened_on`, `expires_on`, `completed_at`, `needs_review`).
  Único parcial: una abierta y no vencida por (cliente, promo), garantizada con el lock de §1.2.
- `loyalty_entries`, **append-only** (tarjeta, trabajo opcional, `delta`, origen `TRABAJO`/`AJUSTE`/
  `TRASPASO`, motivo, actor). Solo `SELECT, INSERT`, con trigger como `job_events`.
- `rewards` (código, cliente opcional, `transferable`, origen `TARJETA`/`MANUAL`/`SORTEO`/`CAMPANA`,
  valor, `expires_on`, estado, `job_id`). Único parcial sobre `job_id` para `CANJEADO`.
- Slug reservado `fidelidad` (`domain/slug.py`, `frontend/src/lib/reservedSlugs.ts`, guarda como la 0010).

### Migraciones siguientes

`0017` (sorteos): `raffles`, `raffle_entries`. `0018` (WhatsApp): `whatsapp_accounts`,
`customer_consents` (append-only), `notifications`. `0019` (campañas): `campaigns`,
`campaign_recipients`.

---

## 3. Total en $0

`domain/deposit.py`: `total_agreed(base, surcharge, discount, reward=0)` acepta 0 solo con `reward > 0`;
`balance_due` acepta total 0. Todo cálculo del total resta el premio:
`application/services/job_service.py`, `operation_service.py`, `persistence/repositories/cash.py`
(`_total`), `crm.py` (`_total`), `schemas/{operation,cash,crm}.py` y el frontend (`operacion/`, `caja/`).

- `charge-and-deliver` con saldo 0 no exige medio de pago.
- `_has_paid_previous_service` ignora trabajos de total 0: un cliente nuevo con un vale no se lleva
  después el auto debiendo.
- El premio baja lo facturado; la caja no cambia.

---

## 4. Endpoints (prefijo `/v1`)

Importes en centavos. Altas y acciones con `Idempotency-Key`; la clave **distingue la acción**. Recurso
ajeno 404; permiso faltante 403. Colecciones paginadas (ADR-0006).

| Ruta | Permiso | PR |
|---|---|---|
| `GET/POST /loyalty/promos`, `PATCH /loyalty/promos/{id}`, `POST …/{activate,deactivate,delete}` | dueño | 7C.1 |
| `GET /loyalty/customers?promo_id=&filter=`, `GET /customers/{id}/loyalty` | `CLIENTES_VER` | 7C.1 |
| `POST /customers/{id}/loyalty/adjust`, `…/recalculate` | dueño | 7C.1 |
| `GET /loyalty/rewards?status=`, `POST /loyalty/rewards`, `POST /loyalty/rewards/{id}/void` | ver: `CLIENTES_VER`; resto dueño | 7C.1 |
| `GET /loyalty/rewards/lookup?code=` | `COBROS_REGISTRAR` | 7C.1 |
| `POST /jobs/{id}/reward`, `POST /jobs/{id}/reward/remove` | §1.4 | 7C.1 |
| `POST /jobs/{id}/customer` (asignar o crear; cambiar uno ya puesto: dueño con motivo) | `JOBS_OPERAR` | 7C.1 |
| `GET /loyalty/summary?promo_id=&from=&to=` | `REPORTES_VER` | 7C.1 |
| `GET /loyalty/summary/jobs?promo_id=&from=&to=` | `REPORTES_VER` y `CLIENTES_VER` (lleva nombres) | 7C.1 |
| `GET/POST /loyalty/raffles`, `GET …/{id}/entries`, `POST …/{id}/{draw,delete}` | dueño | 7C.3 |
| `GET/PUT /whatsapp/account`, `GET /notifications`, `POST /notifications/{id}/retry`, `PUT /customers/{id}/consent` | dueño; consentimiento `CLIENTES_EDITAR` | 7C.4 |
| `GET /loyalty/cards/{id}/image.png` | `CLIENTES_VER` | 7C.4 |
| `GET/POST /public/whatsapp/{webhook_key}` | firma de Meta | 7C.4 |
| `GET/POST /loyalty/campaigns`, `POST …/preview`, `…/{id}/send`, `…/{id}/cancel`, `GET …/{id}` | dueño | 7C.5 |

**Filtros** (enmienda de 7C.1): `/loyalty/customers?filter=` admite `TODOS`, `CON_TARJETA`, `A_UNO`,
`VISITARON` y `VUELVEN` (con `from`/`to`), `INACTIVOS` y `POR_VENCER` (con `days`, 30 por defecto);
`/loyalty/rewards?status=` admite `DISPONIBLE`, `CANJEADO`, `ANULADO` y `VENCIDO` (derivado). Una
**visita** es un trabajo con cliente que no se canceló por demora. La lista de «plata de trabajos que
sumaron» es `/loyalty/summary/jobs`.

### Resumen: definiciones

| Número | Definición |
|---|---|
| Clientes con tarjeta | Clientes distintos con una tarjeta abierta, no vencida, de promo viva. |
| A 1 de premiar | Visitas: falta 1. Plata: falta 20 % o menos. |
| Premios disponibles | Disponibles y no vencidos, hoy. |
| Canjeados / vencidos | Con canje o vencimiento dentro del período. |
| Costo de premios | Σ `reward_discount_cents` de los trabajos con canje en el período. |
| Plata de trabajos que sumaron | Σ `pagado_que_cuenta` de los trabajos con sello en el período, cada trabajo una vez. Cada promo mide con la regla con la que sumó; entre promos, la unión de alcances. |
| Vuelven | De los clientes con visita en el período, cuántos tienen 2 o más. El total es la lista `VISITARON`. |

Cada número abre la lista que lo forma, y la lista tiene que dar el mismo número.

---

## 5. WhatsApp (PR 7C.4)

- **Cuenta por negocio:** `phone_number_id`, `waba_id`, token y app secret **cifrados** (Fernet,
  `CREDENTIALS_ENCRYPTION_KEY` por ambiente, rotable). Sin la clave, guardar credenciales es 503; el
  resto de la app arranca igual. La API nunca devuelve el token.
- **Plantillas:** el negocio las aprueba en Meta y carga nombre e idioma para `tarjeta`, `premio` y
  `campaña`. Las variables van en orden fijo, documentado en la pantalla.
- **Consentimiento:** último registro manda; con fecha, origen (`TURNERO`, `RECEPCION`, `FICHA`, `BAJA`) y
  actor. La casilla del turnero viene destildada y **no revierte una baja** (el teléfono no está
  verificado). Sin consentimiento no sale nada; el enlace `wa.me` sigue.
- **Cola** (`notifications`): `PENDIENTE`, `ENVIANDO`, `ENVIADO`, `ENTREGADO`, `FALLIDO`, `INCIERTO`,
  `CANCELADO`. Únicos: (premio, plantilla), (tarjeta, plantilla), (campaña, cliente).
- **Reintentos:** 5, a 1 min, 5 min, 30 min, 2 h y 12 h, solo ante 429, 5xx o error de conexión. Otro 4xx
  es `FALLIDO`. Respuesta perdida después de enviar, o fila en `ENVIANDO` más de 10 min, es `INCIERTO`:
  **no se reintenta solo**.
- **Antes de enviar** se vuelve a mirar consentimiento, estado y vigencia; si no, `CANCELADO`.
- **Worker:** `python -m app.cli.notification_worker`, servicio propio en Railway, rol `carwash_app`. Los
  negocios con trabajo pendiente salen de una función `SECURITY DEFINER` que devuelve solo ids; el resto
  corre con `app.tenant_id` fijado. `FOR UPDATE SKIP LOCKED` con índice (`status`, `next_attempt_at`).
- **Webhook:** `webhook_key` aleatorio por negocio, firma `X-Hub-Signature-256` verificada con su app
  secret. Actualiza `ENTREGADO`/`FALLIDO` y registra la baja cuando el cliente responde «BAJA».
- **Imagen de la tarjeta:** PNG generado en el servidor y subido a Meta al enviar; no queda en una URL
  pública.

**Enmienda 2026-12-30 (7C.4): conectar con un botón.** Reemplaza a lo de arriba donde difiera.

- **Conexión:** Embedded Signup de Meta. Hay **una** app de Meta, de la plataforma: `META_APP_ID`,
  `META_APP_SECRET`, `META_CONFIG_ID` y `META_VERIFY_TOKEN` van por ambiente. El negocio toca «Conectar
  WhatsApp» y no pega ningún dato; por negocio se guarda el token cifrado y los ids de su cuenta. Sin
  las variables de Meta o la clave de cifrado, conectar es 503.
- **Endpoints:** `GET /whatsapp/account` y `POST /whatsapp/account/{connect,disconnect,refresh}` (dueño;
  reemplazan a `PUT /whatsapp/account`).
- **Webhook:** único, `GET/POST /v1/webhooks/whatsapp`, firmado con el app secret de la plataforma; el
  negocio sale de `waba_id`. (`/public/whatsapp` chocaba con `/public/{slug}`.)
- **Plantillas:** las crea la app (`carwash_tarjeta`, `carwash_premio`, `es_AR`). La de campaña queda
  para 7C.5.
- **Aviso de tarjeta:** con el **primer sello** de una tarjeta que queda abierta; como mucho uno por
  movimiento. La tarjeta que nace completa avisa solo el premio.
- **Reintentos:** además de 429, 5xx y error de conexión, se reintenta ante los códigos de límite de Meta
  (4, 80007, 130429, 131048, 131056, 131064), que pueden llegar con 400.
- **Consentimiento:** queda atado al teléfono con el que se dio; si cambia, no vale. Turnero y recepción
  solo otorgan y **no revierten una baja**; la revierte solo la ficha.
- **Token vencido** (190): los avisos esperan y la pantalla pide volver a conectar; a los 7 días se
  cancelan.

---

**Ajustes de la revisión (2026-12-31).** La baja sigue al **número**, no a la ficha: la registran
también las fichas que alguna vez lo tuvieron, y una casilla no la revierte desde otra ficha.
Sacar el permiso en una ficha tampoco lo revierte una casilla. Además de 190, los códigos 0, 10,
200–299 y 131005 piden reconectar. El PIN de dos pasos se deriva del secreto de la app cuando no
hay uno guardado legible.

## 6. Campañas (PR 7C.5)

- Grupos: `INACTIVOS(N días)`, `A_UNO_DEL_PREMIO`, `PREMIO_POR_VENCER(N días)`, `TODOS`.
- `preview` devuelve cuántos reciben y cuántos quedan fuera, por motivo (sin teléfono, sin
  consentimiento, tope).
- `send` congela los destinatarios. Si la campaña entrega un vale, solo a quienes se les encola.
- **Tope:** un mensaje de campaña por cliente cada N días (configurable, 7 por defecto).
- Cancelar anula lo no enviado y sus vales.
- Resultado: enviados, entregados, fallidos, canjeados y **volvieron en 30 días** (coincidencia en el
  tiempo, y la pantalla lo dice así).

---

## 7. Frontend (`app/(protected)/fidelidad/`)

Entrada en `components/layout/Sidebar.tsx`. Pestañas **Resumen, Promos, Clientes, Premios** (7C.2),
**Sorteos** (7C.3), **Avisos** (7C.4), **Campañas** (7C.5). Además: tarjeta y premios en la ficha del
cliente; en el trabajo, asignar cliente, ver premios disponibles, canjear por código y quitar.

- Sin librería de gráficos: números, tablas y barras simples.
- El canje se deshabilita sin señal o con operaciones de ese trabajo en cola.
- Todo campo del formulario **tiene un test que prueba que cambia el comportamiento** (la trampa de
  `CONFIGURACION`).
- Los tipos salen de `openapi-typescript`.

---

## 8. Invariantes (T3)

| # | Invariante |
|---|---|
| F1 | La suma de movimientos de un trabajo es la que dan sus datos actuales; `sync_job` dos veces no agrega nada. |
| F2 | Ningún trabajo sin cobrar, sin cliente o anterior a la activación aporta. |
| F3 | Un premio `CANJEADO` tiene exactamente un trabajo; un trabajo, a lo sumo un premio. |
| F4 | Editar, apagar o eliminar una promo no cambia premios emitidos ni la regla de tarjetas abiertas. |
| F5 | La caja cuadra igual que antes (F7 A4) con trabajos de $0. |
| F6 | Cada número del Resumen coincide con su lista. |
| F7 | Un aviso no sale dos veces; ningún reintento es infinito. |
| F8 | Nada sale sin consentimiento vigente. |
| F9 | Un negocio no ve promos, premios, credenciales ni avisos de otro. |

T3: Tester de aislamiento y Revisor adversarial (agentes distintos del implementador), **máximo 2
rondas**. `/code-review` es compuerta. Casos: canje doble simultáneo, anular tras canjear, cancelar con
premio, editar a mitad de tarjeta, webhook con firma falsa, campaña reenviada, envío tras «BAJA».

---

## 9. PII y secretos

Token, app secret y clave de cifrado: nunca en logs, Sentry ni respuestas. Teléfono, nombre, código de
premio y motivos van en el scrubbing. `last_error` guarda el código de Meta, no el cuerpo.

---

## 10. Aceptación y checkpoint (T4, staging)

| # | Criterio |
|---|---|
| A1 | Con «4 visitas → lavado gratis», el 4.º cobro emite el premio; el 5.º cuesta $0, queda `COBRADO` y no suma. |
| A2 | Anular un cobro descuenta el sello y anula el premio sin usar. |
| A3 | Una promo por plata con 20 % y un vale a mano canjeado por código funcionan. |
| A4 | Cambiar 4 por 6 no toca la tarjeta empezada. |
| A5 | El Resumen coincide con las listas y con la caja. |
| A6 | Un sorteo cerrado da un ganador y no se puede volver a sortear. |
| A7 | El premio llega por WhatsApp una vez; con Meta caída, 5 reintentos y error visible. |
| A8 | Una campaña a un grupo de prueba; tras «BAJA», ese cliente queda fuera de la siguiente. |

---

## 11. Entrega

| PR | Contenido | Aceptación |
|---|---|---|
| 7C.1 | `0016`, dominio, `sync_job`, premios, canje, cliente en el trabajo, $0, resumen | A1–A4 |
| 7C.2 | Sección Fidelidad, ficha, cobro | A1–A5 en pantalla |
| 7C.3 | Sorteos | A6 |
| 7C.4 | WhatsApp | A7 |
| 7C.5 | Campañas | A8 |

**Del dueño, en paralelo:** alta en Meta y plantillas con el negocio beta; clave de cifrado y servicio
del worker en Railway; consultar las condiciones legales del sorteo antes de usarlo con clientes.

## 12. Fuera de la Fase 7C

Gift card vendida y premios sobre productos (F9), niveles o premios intermedios, promos por día u
horario, referidos automáticos, chances múltiples en sorteos, chat de respuestas de WhatsApp.
