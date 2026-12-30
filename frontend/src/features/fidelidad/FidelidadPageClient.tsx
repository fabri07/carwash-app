"use client";

import { useState } from "react";
import { Lock } from "lucide-react";

import { EmptyState } from "@/components/ui/empty-state";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useBusinessTimeZone } from "@/features/operacion/queries";
import { useNow } from "@/features/operacion/useNow";
import { useCan, useIsOwner, usePermissionsLoaded } from "@/hooks/usePermission";
import { todayInZone } from "@/lib/period";
import { CustomersTab, type CustomersPreset } from "./CustomersTab";
import { PromosTab } from "./PromosTab";
import { RafflesTab } from "./RafflesTab";
import { RewardsTab, type RewardsPreset } from "./RewardsTab";
import { SummaryTab } from "./SummaryTab";
import type { Range } from "./service";

/**
 * `/fidelidad` (FASE-7C-CONTRATO §7). El tablero pide `REPORTES_VER`; clientes y premios,
 * `CLIENTES_VER`; las promos y los sorteos son del dueño. Ocultar no es autorizar: el servidor decide igual.
 */
export function FidelidadPageClient() {
  const can = useCan();
  const isOwner = useIsOwner();
  const loaded = usePermissionsLoaded();
  if (!isOwner && !loaded) return <p className="text-sm text-muted-foreground">Cargando…</p>;
  const report = can("REPORTES_VER");
  const named = can("CLIENTES_VER");
  if (!report && !named) {
    return (
      <section className="rounded-xl border bg-card">
        <EmptyState
          icon={<Lock className="h-6 w-6" />}
          title="No tenés acceso a Fidelidad"
          description="Si lo necesitás, pedile el permiso al dueño del negocio."
          action={{ label: "Volver al inicio", href: "/dashboard" }}
        />
      </section>
    );
  }
  return <Fidelidad report={report} named={named} owner={isOwner} />;
}

function Fidelidad({ report, named, owner }: { report: boolean; named: boolean; owner: boolean }) {
  const timeZone = useBusinessTimeZone();
  const today = todayInZone(new Date(useNow(60_000)), timeZone);
  const [range, setRange] = useState<Range>(() => ({ from: `${today.slice(0, 8)}01`, to: today }));
  const [tab, setTab] = useState(report ? "resumen" : "clientes");
  // Tocar un número del resumen abre su lista con ese filtro; `key` la remonta con lo nuevo.
  const [customers, setCustomers] = useState<CustomersPreset & { key: number }>({
    filter: "TODOS",
    promoId: "",
    range,
    key: 0,
  });
  const [rewards, setRewards] = useState<RewardsPreset & { key: number }>({
    status: "",
    promoId: "",
    range: null,
    key: 0,
  });

  return (
    <section aria-labelledby="fidelidad-title" className="space-y-4">
      <div>
        <h1 id="fidelidad-title" className="text-2xl font-semibold">
          Fidelidad
        </h1>
        <p className="text-sm text-muted-foreground">
          Tus promos, las tarjetas de tus clientes y los premios que ganaron.
        </p>
      </div>
      <Tabs value={tab} onValueChange={setTab}>
        <TabsList className="h-auto flex-wrap justify-start">
          {report && <TabsTrigger value="resumen">Resumen</TabsTrigger>}
          {owner && <TabsTrigger value="promos">Promos</TabsTrigger>}
          {owner && <TabsTrigger value="sorteos">Sorteos</TabsTrigger>}
          {named && <TabsTrigger value="clientes">Clientes</TabsTrigger>}
          {named && <TabsTrigger value="premios">Premios</TabsTrigger>}
        </TabsList>
        {report && (
          <TabsContent value="resumen">
            <SummaryTab
              range={range}
              onRange={setRange}
              onCustomers={(preset) => {
                setCustomers((c) => ({ ...preset, key: c.key + 1 }));
                setTab("clientes");
              }}
              onRewards={(preset) => {
                setRewards((r) => ({ ...preset, key: r.key + 1 }));
                setTab("premios");
              }}
            />
          </TabsContent>
        )}
        {owner && (
          <TabsContent value="promos">
            <PromosTab />
          </TabsContent>
        )}
        {owner && (
          <TabsContent value="sorteos">
            <RafflesTab today={today} />
          </TabsContent>
        )}
        {named && (
          <TabsContent value="clientes">
            <CustomersTab key={customers.key} preset={{ ...customers, range }} />
          </TabsContent>
        )}
        {named && (
          <TabsContent value="premios">
            <RewardsTab key={rewards.key} preset={rewards} />
          </TabsContent>
        )}
      </Tabs>
    </section>
  );
}
