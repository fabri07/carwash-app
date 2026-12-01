import type { Metadata } from "next";

import { CajaPageClient, type CajaSearch } from "@/features/caja/CajaPageClient";

export const metadata: Metadata = {
  title: "Caja | carwash.app",
};

export default async function CajaPage({ searchParams }: { searchParams: Promise<CajaSearch> }) {
  return <CajaPageClient search={await searchParams} />;
}
