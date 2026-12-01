import type { Metadata } from "next";

import { CustomerPageClient } from "@/features/clientes/CustomerPageClient";

export const metadata: Metadata = {
  title: "Cliente | carwash.app",
};

export default async function CustomerPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <CustomerPageClient id={id} />;
}
