import type { Metadata } from "next";

import { GastosPageClient } from "@/features/gastos/GastosPageClient";

export const metadata: Metadata = {
  title: "Gastos | carwash.app",
};

export default function GastosPage() {
  return <GastosPageClient />;
}
