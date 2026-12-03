import type { Metadata } from "next";

import { ResumenPageClient } from "@/features/resumen/ResumenPageClient";

export const metadata: Metadata = {
  title: "Resumen | carwash.app",
};

export default function ResumenPage() {
  return <ResumenPageClient />;
}
