# Alta de WhatsApp en Meta

Lo que hace **el dueño de carwash.app una sola vez**. Cada negocio, después, solo toca «Conectar WhatsApp».
Meta cambia los nombres de sus pantallas: si algo no coincide, manda la documentación de
[Embedded Signup](https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/overview).

## 1. Antes

- Documentación legal del negocio que opera carwash.app (CUIT, constancia de inscripción).
- Política de privacidad publicada: `https://app.carwashdetailapp.com/privacidad` (en staging,
  `https://staging.carwashdetailapp.com/privacidad`). **Leela y corregí lo que haga falta.**
- El buzón `privacidad@carwashdetailapp.com` tiene que existir y leerse.

## 2. Portfolio y app

1. En Meta Business Suite, crear el portfolio del negocio e iniciar la **verificación del negocio**.
2. En developers.facebook.com, crear una app de tipo Business con el caso de uso **WhatsApp**, asociada a
   ese portfolio. Cargar ícono, URL de privacidad y categoría.
3. En **Facebook Login for Business**: activar Client OAuth, Web OAuth, Enforce HTTPS, Embedded Browser
   OAuth, Strict Mode y «Login with the JavaScript SDK». En *Allowed domains* y *Valid OAuth redirect URIs*,
   agregar los dos dominios de la app (staging y producción).
4. Crear una **configuración** para Embedded Signup (versión 4). En el vencimiento del token elegir **«nunca»**
   si la consola lo ofrece; si solo hay 60 días, cada negocio va a tener que volver a conectar cada 60 días.
   Guardar el *configuration ID*.

## 3. Variables (Railway, por ambiente)

Van en el servicio de la API **y** en el del worker. Nunca en el repo ni en un chat.

| Variable | De dónde sale |
|---|---|
| `META_APP_ID`, `META_APP_SECRET` | App → Configuración → Básica |
| `META_CONFIG_ID` | La configuración de Login for Business |
| `META_VERIFY_TOKEN` | Una cadena larga que inventás vos |
| `CREDENTIALS_ENCRYPTION_KEY` | `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` |

La clave de cifrado es distinta en cada ambiente. Para rotarla, se pone la nueva **adelante**, separada por
coma de la vieja.

## 4. Webhook

En la app de Meta, WhatsApp → Configuración:

- *Callback URL*: `https://api-staging.carwashdetailapp.com/v1/webhooks/whatsapp` (y la de producción).
- *Verify token*: el mismo `META_VERIFY_TOKEN`.
- Suscribirse a `messages`, `message_template_status_update`, `template_category_update` y `account_update`.
- Pasar la app a modo **Live**: en modo desarrollo algunos avisos de Meta no llegan.

## 5. Worker

1. En Railway, crear el servicio `worker-staging` en el mismo proyecto, con las mismas variables que
   `api-staging` (menos `DATABASE_URL_SYNC`) más `SERVICE_ROLE=worker`. Sin Pre-Deploy Command y sin dominio
   público.
2. En GitHub, en el environment `staging`, crear la variable `WHATSAPP_WORKER=true`. Sin ella el deploy no
   toca el worker.

## 6. Probar antes de la revisión

Con tu propio usuario como administrador de la app podés conectar **tu** número y probar todo. Anotá:

- ¿Deja seguir usando WhatsApp Business en el mismo número («coexistencia»)?
- ¿Cuándo vence el token?
- ¿Con qué categoría quedaron las dos plantillas (utilidad o marketing)?

## 7. App Review (para conectar negocios de terceros)

Pide acceso avanzado a dos permisos, cada uno con su video de pantalla y una explicación:

- **`whatsapp_business_messaging`**: en carwash.app, cobrar un trabajo de un cliente con permiso dado y
  mostrar el aviso llegando al teléfono.
- **`whatsapp_business_management`**: tocar «Conectar WhatsApp», completar la ventana y mostrar las dos
  plantillas creadas.

Explicación: «Lavaderos y talleres usan carwash.app para avisar a sus propios clientes, que lo aceptaron, del
avance de su tarjeta de fidelidad y de sus premios, desde su número».

Aprobado eso, pedir **Access Verification** (sube de 10 a 200 negocios nuevos cada 7 días).

## 8. Cada negocio

1. Fidelidad → Avisos → «Conectar WhatsApp».
2. Cargar su tarjeta de pago en Meta (le cobran a él cada mensaje).

En el servicio del worker, sumar también `RAILWAY_DEPLOYMENT_DRAINING_SECONDS=60`: así un deploy
deja terminar el envío en curso en vez de cortarlo (quedaría como «incierto»).
