import type { Metadata } from "next";

import { FidelidadPageClient } from "@/features/fidelidad/FidelidadPageClient";

export const metadata: Metadata = {
  title: "Fidelidad | carwash.app",
};

export default function FidelidadPage() {
  return <FidelidadPageClient />;
}
