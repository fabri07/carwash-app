import type { Metadata } from "next";
import { Suspense } from "react";

import { ClientesPageClient } from "@/features/clientes/ClientesPageClient";

export const metadata: Metadata = {
  title: "Clientes | carwash.app",
};

export default function ClientesPage() {
  // `useSearchParams` pide un límite de Suspense para que el build no falle.
  return (
    <Suspense fallback={null}>
      <ClientesPageClient />
    </Suspense>
  );
}
