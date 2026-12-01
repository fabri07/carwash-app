"use client";

import { useEffect, useRef, useState } from "react";
import { Plus, Search, UserRound } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useQueryClient } from "@tanstack/react-query";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Guard } from "@/features/operacion/Guard";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import { useCan } from "@/hooks/usePermission";
import { FormSubmitError } from "@/lib/errors";
import { formatARS } from "@/lib/money";
import { cn } from "@/lib/utils";
import { CustomerForm } from "./CustomerForm";
import { ExportCsvButton } from "./ExportCsvButton";
import { customerError, customerPhone, formatPlate } from "./format";
import { Pager } from "./Pager";
import { clientesKeys, useCustomerSearch } from "./queries";
import { toCreatePayload, type CustomerInput } from "./schemas";
import { createCustomer } from "./service";
import type { CustomerCard } from "./types";

export const PAGE_SIZE = 25;
const SEARCH_DELAY_MS = 300;

/** Página de la URL (`?page=`, desde 1). Cualquier cosa que no sea un entero ≥ 1 es la primera. */
export function pageFromParam(raw: string | null): number {
  if (!raw || !/^\d+$/.test(raw)) return 1;
  return Math.max(1, Number(raw));
}

function ResultRow({ c }: { c: CustomerCard }) {
  const plates = c.vehicles.map((v) => v.plate).filter((p): p is string => Boolean(p));
  const phone = customerPhone(c);
  return (
    <li>
      <Link
        href={`/clientes/${c.id}`}
        className="flex min-h-16 flex-col gap-1 rounded-xl border bg-card p-3 hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring sm:flex-row sm:items-center sm:justify-between"
      >
        <div className="min-w-0">
          <p className="truncate text-base font-semibold">{c.name}</p>
          <p className="text-sm text-muted-foreground">{phone || "Sin teléfono"}</p>
          {plates.length > 0 && (
            <p className="mt-1 flex flex-wrap gap-1">
              {plates.map((p) => (
                <Badge key={p} variant="outline" className="font-mono">
                  {formatPlate(p)}
                </Badge>
              ))}
            </p>
          )}
        </div>
        <dl className="flex shrink-0 gap-4 text-sm sm:text-right">
          <div>
            <dt className="text-xs text-muted-foreground">Lavados</dt>
            <dd className="tabular-nums">{c.stats.washes}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted-foreground">Facturado</dt>
            <dd className="tabular-nums">{formatARS(c.stats.invoiced_cents)}</dd>
          </div>
          {c.stats.debt_cents > 0 && (
            <div>
              <dt className="text-xs text-muted-foreground">Debe</dt>
              <dd className="font-semibold tabular-nums text-destructive">
                {formatARS(c.stats.debt_cents)}
              </dd>
            </div>
          )}
        </dl>
      </Link>
    </li>
  );
}

function SearchScreen() {
  const router = useRouter();
  const params = useSearchParams();
  const queryClient = useQueryClient();
  const can = useCan();
  const canEdit = can("CLIENTES_EDITAR");
  const canExport = can("REPORTES_VER");

  const urlQ = params.get("q") ?? "";
  const page = pageFromParam(params.get("page"));
  const offset = (page - 1) * PAGE_SIZE;

  // Lo que se tipea vive local; a la URL va con debounce y volviendo a la primera página.
  const [text, setText] = useState(urlQ);
  const q = useDebouncedValue(text.trim(), SEARCH_DELAY_MS);
  const latest = useRef({ urlQ, replace: router.replace });
  latest.current = { urlQ, replace: router.replace };
  // Último `q` que esta pantalla mandó a la URL: si la URL cambia por otro lado (atrás/adelante),
  // el cuadro de búsqueda la sigue; si cambió por lo que se tipeó, no se pisa lo que se escribe.
  const pushedQ = useRef(urlQ);
  useEffect(() => {
    if (urlQ !== pushedQ.current) {
      pushedQ.current = urlQ;
      setText(urlQ);
    }
  }, [urlQ]);
  useEffect(() => {
    if (q === latest.current.urlQ) return;
    pushedQ.current = q;
    latest.current.replace(q ? `/clientes?q=${encodeURIComponent(q)}` : "/clientes");
  }, [q]);

  const [creating, setCreating] = useState(false);
  const search = useCustomerSearch(urlQ, offset, PAGE_SIZE);
  const data = search.data;

  function goTo(nextOffset: number) {
    const next = nextOffset / PAGE_SIZE + 1;
    const qs = new URLSearchParams();
    if (urlQ) qs.set("q", urlQ);
    if (next > 1) qs.set("page", String(next));
    const s = qs.toString();
    router.replace(s ? `/clientes?${s}` : "/clientes");
  }

  async function onCreate(values: CustomerInput) {
    try {
      const created = await createCustomer(toCreatePayload(values));
      await queryClient.invalidateQueries({ queryKey: clientesKeys.all });
      setCreating(false);
      router.push(`/clientes/${created.id}`);
    } catch (e) {
      throw new FormSubmitError(customerError(e));
    }
  }

  let body: React.ReactNode;
  if (search.isError && !data) {
    body = (
      <div role="alert" className="rounded-xl border border-destructive/40 bg-card p-6 text-center">
        <p className="font-medium text-destructive">No pudimos buscar clientes.</p>
        <p className="mt-1 text-sm text-muted-foreground">Revisá tu conexión y probá de nuevo.</p>
        <Button type="button" className="mt-3" onClick={() => void search.refetch()}>
          Reintentar
        </Button>
      </div>
    );
  } else if (!data) {
    body = <p className="text-sm text-muted-foreground">Buscando…</p>;
  } else if (data.items.length === 0 && data.total === 0) {
    body = (
      <section className="rounded-xl border bg-card">
        <EmptyState
          icon={<UserRound className="h-6 w-6" />}
          title={urlQ ? `No encontramos a nadie con «${urlQ}»` : "Todavía no hay clientes"}
          description={
            urlQ
              ? "Probá con otra patente, parte del teléfono o el nombre."
              : "Los clientes aparecen cuando reservan un turno o cuando cargás un ingreso."
          }
          action={
            canEdit ? { label: "Crear cliente", onClick: () => setCreating(true) } : undefined
          }
        />
      </section>
    );
  } else {
    body = (
      <>
        {search.isError && (
          <p role="alert" className="text-sm text-destructive">
            No pudimos actualizar la lista. Mostramos lo último que tenemos.
          </p>
        )}
        {data.items.length === 0 && (
          <p role="status" className="text-sm text-muted-foreground">
            Esa página no existe: hay {data.total} en total. Volvé con los botones de abajo.
          </p>
        )}
        <ul className={cn("space-y-2", search.isFetching && "opacity-70")} aria-label="Clientes">
          {data.items.map((c) => (
            <ResultRow key={c.id} c={c} />
          ))}
        </ul>
        <Pager
          total={data.total}
          limit={data.limit}
          offset={data.offset}
          shown={data.items.length}
          onOffset={goTo}
        />
      </>
    );
  }

  return (
    <section aria-labelledby="clientes-title" className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 id="clientes-title" className="text-2xl font-semibold">
            Clientes
          </h1>
          <p className="text-sm text-muted-foreground">Buscá por patente, teléfono o nombre.</p>
        </div>
        <div className="flex flex-wrap items-start gap-2">
          {canExport && <ExportCsvButton />}
          {canEdit && (
            <Button type="button" onClick={() => setCreating(true)}>
              <Plus aria-hidden="true" />
              Nuevo cliente
            </Button>
          )}
        </div>
      </div>

      <div className="relative">
        <Search
          aria-hidden="true"
          className="pointer-events-none absolute left-3 top-1/2 h-5 w-5 -translate-y-1/2 text-muted-foreground"
        />
        <Input
          type="search"
          inputMode="search"
          aria-label="Buscar cliente"
          placeholder="Patente, teléfono o nombre"
          autoComplete="off"
          autoCapitalize="characters"
          className="pl-10"
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
      </div>

      {body}

      <Dialog open={creating} onOpenChange={setCreating}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Nuevo cliente</DialogTitle>
            <DialogDescription>
              Alta manual. Después podés vincularle sus autos desde su ficha.
            </DialogDescription>
          </DialogHeader>
          {creating && <CustomerForm onSubmit={onCreate} onCancel={() => setCreating(false)} />}
        </DialogContent>
      </Dialog>
    </section>
  );
}

/** `/clientes` (FASE-7-CONTRATO §6, PR 7.4): el buscador. La URL lleva `?q=` y `?page=`. */
export function ClientesPageClient() {
  return (
    <Guard permission="CLIENTES_VER" title="clientes">
      <SearchScreen />
    </Guard>
  );
}
