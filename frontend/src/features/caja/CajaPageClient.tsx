"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { ChevronLeft, ChevronRight } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Guard } from "@/features/operacion/Guard";
import { QueueBanner } from "@/features/operacion/QueueBanner";
import { useBusinessTimeZone, usePaymentMethods } from "@/features/operacion/queries";
import { TOUCH_TARGET } from "@/features/operacion/touch";
import { useNow } from "@/features/operacion/useNow";
import { useOperacionSubmit } from "@/features/operacion/useOperacionSubmit";
import { useCan } from "@/hooks/usePermission";
import { addDays, isIsoDate, todayInZone } from "@/lib/period";
import { cn } from "@/lib/utils";
import { DaySummary } from "./DaySummary";
import { DebtsList } from "./DebtsList";
import { cajaErrorMessage } from "./errors";
import { Ledger, rangeError, type LedgerState } from "./Ledger";
import { useCashDay } from "./queries";
import { TipsBagPanel } from "./TipsBagPanel";

/** Lo que llega de la URL (`/caja?date=…&desde=…`), sin validar. */
export interface CajaSearch {
  date?: string;
  desde?: string;
  hasta?: string;
  medio?: string | string[];
  tipo?: string | string[];
  pagina?: string | string[];
  filas?: string | string[];
}

const PAGE_SIZES = [25, 50, 100];

/** "lunes 23/11" de un `YYYY-MM-DD` (el día calendario no tiene zona: se arma en UTC). */
function dayLabel(iso: string): string {
  const d = new Date(`${iso}T12:00:00Z`);
  const weekday = new Intl.DateTimeFormat("es-AR", { timeZone: "UTC", weekday: "long" }).format(d);
  return `${weekday} ${iso.slice(8, 10)}/${iso.slice(5, 7)}`;
}

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Un parámetro repetido (`?medio=a&medio=b`) llega como arreglo: se toma el primero. */
function single(value: string | string[] | undefined): string | undefined {
  return Array.isArray(value) ? value[0] : value;
}

function nonNegativeInt(value: string | undefined): number {
  const n = Number(value);
  return Number.isSafeInteger(n) && n > 0 ? n : 0;
}

/**
 * `/caja`: caja del día, libro, bolsa de propinas, deudas y cierres (FASE-7-CONTRATO §6). Verla pide
 * `CAJA_VER`; cerrar la caja pide además `COBROS_REGISTRAR`. Los filtros viven en la URL: un enlace
 * reproduce lo que se ve. "Hoy" es el del negocio, no el del navegador.
 */
export function CajaPageClient({ search = {} }: { search?: CajaSearch }) {
  return (
    <Guard permission="CAJA_VER" title="la caja">
      <Caja search={search} />
    </Guard>
  );
}

function fromSearch(search: CajaSearch) {
  const medio = single(search.medio);
  const filas = Number(single(search.filas));
  return {
    picked: search.date && isIsoDate(search.date) ? search.date : null,
    ledger: {
      from: search.desde && isIsoDate(search.desde) ? search.desde : "",
      to: search.hasta && isIsoDate(search.hasta) ? search.hasta : "",
      method: medio && UUID_RE.test(medio) ? medio : "",
      kind: single(search.tipo) ?? "",
      offset: nonNegativeInt(single(search.pagina)),
      limit: PAGE_SIZES.includes(filas) ? filas : PAGE_SIZES[0]!,
    },
  };
}

function Caja({ search }: { search: CajaSearch }) {
  const can = useCan();
  const router = useRouter();
  // Un solo submit por pantalla: vacía la cola al volver la señal (los cobros offline llegan a la caja).
  useOperacionSubmit();
  const timeZone = useBusinessTimeZone();
  const now = useNow(30_000);
  const today = todayInZone(new Date(now), timeZone);
  const methods = usePaymentMethods();

  const initial = fromSearch(search);
  const [picked, setPicked] = useState<string | null>(initial.picked);
  const [ledger, setLedger] = useState(initial.ledger);
  // Última URL que armó esta pantalla: si `search` cambia por otro lado (el enlace "Caja" del menú,
  // atrás/adelante, un enlace pegado), el estado la sigue; si la armó ella, no se pisa.
  const pushedKey = useRef(JSON.stringify(search));
  const searchKey = JSON.stringify(search);
  useEffect(() => {
    if (searchKey === pushedKey.current) return;
    pushedKey.current = searchKey;
    const next = fromSearch(search);
    setPicked(next.picked);
    setLedger(next.ledger);
  }, [searchKey, search]);
  const date = picked ?? today;
  const day = useCashDay(date);
  // Sin rango propio, el libro sigue al día elegido.
  const state: LedgerState = { ...ledger, from: ledger.from || date, to: ledger.to || date };

  const syncUrl = useCallback(
    (nextDate: string | null, l: typeof ledger) => {
      const q = new URLSearchParams();
      if (nextDate) q.set("date", nextDate);
      if (l.from) q.set("desde", l.from);
      if (l.to) q.set("hasta", l.to);
      if (l.method) q.set("medio", l.method);
      if (l.kind) q.set("tipo", l.kind);
      if (l.offset) q.set("pagina", String(l.offset));
      if (l.limit !== PAGE_SIZES[0]) q.set("filas", String(l.limit));
      const qs = q.toString();
      pushedKey.current = JSON.stringify(Object.fromEntries(q));
      router.replace(qs ? `/caja?${qs}` : "/caja", { scroll: false });
    },
    [router],
  );

  function pickDate(next: string | null) {
    // Cambiar de día reinicia el libro (vuelve a seguir al día) y la página.
    const reset = { ...ledger, from: "", to: "", offset: 0 };
    setPicked(next);
    setLedger(reset);
    syncUrl(next, reset);
  }

  function changeLedger(patch: Partial<LedgerState>) {
    const next = { ...ledger, ...patch };
    setLedger(next);
    syncUrl(picked, next);
  }

  const yesterday = addDays(today, -1);
  const canClose = can("CAJA_VER") && can("COBROS_REGISTRAR");
  const methodOptions = (methods.data?.items ?? []).map((m) => ({ id: m.id, label: m.label }));
  const tipsRangeOk = rangeError(state.from, state.to) === null;

  return (
    <section aria-labelledby="caja-title" className="space-y-6">
      <h1 id="caja-title" className="text-2xl font-semibold">
        Caja
      </h1>

      <QueueBanner />

      <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Elegir día">
        <Button
          variant="outline"
          size="icon"
          aria-label="Día anterior"
          onClick={() => pickDate(addDays(date, -1))}
        >
          <ChevronLeft />
        </Button>
        <Button
          variant={date === yesterday ? "default" : "outline"}
          className={TOUCH_TARGET}
          onClick={() => pickDate(yesterday)}
        >
          Ayer
        </Button>
        <Button
          variant={date === today ? "default" : "outline"}
          className={TOUCH_TARGET}
          onClick={() => pickDate(null)}
        >
          Hoy
        </Button>
        <Button
          variant="outline"
          size="icon"
          aria-label="Día siguiente"
          onClick={() => pickDate(addDays(date, 1))}
        >
          <ChevronRight />
        </Button>
        <Input
          type="date"
          aria-label="Ir a un día"
          value={date}
          onChange={(e) => isIsoDate(e.target.value) && pickDate(e.target.value)}
          className={cn(TOUCH_TARGET, "w-auto")}
        />
        <p className="w-full text-sm font-medium capitalize text-muted-foreground sm:w-auto">
          {dayLabel(date)}
        </p>
      </div>

      {day.isLoading && <p className="text-sm text-muted-foreground">Cargando la caja…</p>}
      {day.isError && (
        <p role="alert" className="text-sm text-destructive">
          {cajaErrorMessage(day.error)}
        </p>
      )}
      {day.data && <DaySummary day={day.data} date={date} canClose={canClose} />}

      <TipsBagPanel from={state.from} to={state.to} timeZone={timeZone} enabled={tipsRangeOk} />

      <Ledger state={state} timeZone={timeZone} methods={methodOptions} onChange={changeLedger} />

      <DebtsList timeZone={timeZone} canCharge={can("COBROS_REGISTRAR")} />
    </section>
  );
}
