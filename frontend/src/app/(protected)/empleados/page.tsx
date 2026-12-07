import type { Metadata } from "next";

import { EmpleadosPageClient } from "@/features/empleados/EmpleadosPageClient";

export const metadata: Metadata = {
  title: "Personal | carwash.app",
};

export default function PersonalPage() {
  return <EmpleadosPageClient />;
}
