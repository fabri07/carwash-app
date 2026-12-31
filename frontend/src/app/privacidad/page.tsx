import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "Política de privacidad | carwash.app",
};

const CONTACT = "privacidad@carwashdetailapp.com";

/** Pública y sin sesión: la pide Meta para el alta de WhatsApp (FASE-7C §5). */
export default function PrivacidadPage() {
  return (
    <main className="mx-auto max-w-2xl space-y-6 px-4 py-10 text-sm leading-6">
      <h1 className="text-2xl font-semibold">Política de privacidad</h1>
      <p>
        carwash.app es el sistema que usan lavaderos y talleres de detailing para manejar sus
        turnos, trabajos, cobros y clientes. Cada negocio es responsable de los datos de sus
        clientes; nosotros los guardamos y procesamos por cuenta del negocio.
      </p>

      <section className="space-y-2">
        <h2 className="text-lg font-semibold">Qué datos se guardan</h2>
        <p>
          Nombre, teléfono, correo si lo diste, patente y datos del vehículo, turnos, trabajos,
          pagos y premios del programa de fidelidad del negocio. No guardamos datos de tarjetas de
          pago.
        </p>
      </section>

      <section className="space-y-2">
        <h2 className="text-lg font-semibold">Para qué se usan</h2>
        <p>
          Para que el negocio organice su trabajo, te muestre tus turnos y premios y, si aceptaste,
          te avise por WhatsApp de tu tarjeta y tus premios. No vendemos datos ni los usamos para
          publicidad de terceros.
        </p>
      </section>

      <section className="space-y-2">
        <h2 className="text-lg font-semibold">WhatsApp</h2>
        <p>
          Los avisos salen del número del negocio a través de la plataforma de WhatsApp Business de
          Meta, que recibe tu teléfono y el contenido del mensaje. Para dejar de recibirlos,
          respondé BAJA al mensaje o pedíselo al negocio.
        </p>
      </section>

      <section className="space-y-2">
        <h2 className="text-lg font-semibold">Quién más los recibe</h2>
        <p>
          Los proveedores que alojan el sistema (servidores, base de datos, almacenamiento y
          registro de errores) y Meta para los mensajes de WhatsApp.
        </p>
      </section>

      <section className="space-y-2">
        <h2 className="text-lg font-semibold">Cómo pedir que borren tus datos</h2>
        <p>
          Pedíselo al negocio donde te atendiste, o escribinos a{" "}
          <a className="underline" href={`mailto:${CONTACT}`}>
            {CONTACT}
          </a>{" "}
          indicando el negocio y tu teléfono. También podés pedir ver o corregir tus datos.
        </p>
      </section>
    </main>
  );
}
