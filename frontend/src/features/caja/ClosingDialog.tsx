"use client";

import { useId, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { MoneyInput } from "@/components/ui/money-input";
import { Textarea } from "@/components/ui/textarea";
import { TOUCH_TARGET } from "@/features/operacion/touch";
import { formatARS } from "@/lib/money";
import { cn } from "@/lib/utils";
import { cajaErrorMessage } from "./errors";
import { cajaKeys } from "./queries";
import { closeCash } from "./service";
import type { MethodCash } from "./types";

/** Tope del backend para las notas del cierre. */
const NOTES_MAX = 500;

/**
 * Apertura y cierre de la caja de UN medio (D7-3, opcional): lo que había al abrir y lo que se contó.
 * El esperado lo calcula y guarda el servidor al cerrar (M11): acá solo se estima con lo que se ve.
 * Es una acción en línea (no va por la cola): el esperado tiene que ser el de este momento.
 */
export function ClosingDialog({
  method,
  date,
  onClose,
}: {
  method: MethodCash;
  date: string;
  onClose: () => void;
}) {
  const ids = { opening: useId(), counted: useId(), notes: useId() };
  const qc = useQueryClient();
  const [opening, setOpening] = useState<number | null>(0);
  const [counted, setCounted] = useState<number | null>(null);
  const [notes, setNotes] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Misma clave para el mismo cuerpo (un reintento no duplica); otra si el cuerpo cambió.
  const attempt = useRef<{ body: string; key: string } | null>(null);

  const valid = opening !== null && counted !== null;
  const estimate = opening !== null ? opening + method.net_cents : null;

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (opening === null || counted === null) return;
    const body = {
      business_date: date,
      payment_method_id: method.payment_method_id,
      opening_cents: opening,
      counted_cents: counted,
      ...(notes.trim() ? { notes: notes.trim() } : {}),
    };
    const json = JSON.stringify(body);
    if (attempt.current?.body !== json) {
      attempt.current = { body: json, key: crypto.randomUUID() };
    }
    setBusy(true);
    setError(null);
    try {
      await closeCash(body, attempt.current.key);
      await qc.invalidateQueries({ queryKey: cajaKeys.all });
      onClose();
    } catch (err) {
      setError(cajaErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent>
        <form onSubmit={(ev) => void submit(ev)} className="space-y-4">
          <DialogHeader>
            <DialogTitle>Cerrar la caja de {method.label}</DialogTitle>
            <DialogDescription>
              Contá lo que hay en la mano. El sistema guarda lo que esperaba al cerrar y la
              diferencia; un cobro posterior no cambia este cierre.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-1">
            <Label htmlFor={ids.opening}>Había al abrir</Label>
            <MoneyInput id={ids.opening} value={opening} onChange={setOpening} />
          </div>
          <div className="space-y-1">
            <Label htmlFor={ids.counted}>Contado ahora</Label>
            <MoneyInput id={ids.counted} value={counted} onChange={setCounted} />
          </div>
          {estimate !== null && (
            <p className="text-sm text-muted-foreground">
              Con lo que se ve ahora, se espera {formatARS(estimate)} (apertura más el neto de
              movimientos del día). El valor que cuenta es el que calcula el servidor al cerrar.
            </p>
          )}
          <div className="space-y-1">
            <Label htmlFor={ids.notes}>Notas (opcional)</Label>
            <Textarea
              id={ids.notes}
              value={notes}
              maxLength={NOTES_MAX}
              onChange={(ev) => setNotes(ev.target.value)}
            />
          </div>
          {!valid && (
            <p role="status" className="text-sm text-muted-foreground">
              Escribí los dos importes (por ejemplo 20.000 o 1.500,50).
            </p>
          )}
          {error && (
            <p role="alert" className="text-sm font-medium text-destructive">
              {error}
            </p>
          )}
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              className={cn(TOUCH_TARGET)}
              disabled={busy}
              onClick={onClose}
            >
              Volver
            </Button>
            <Button type="submit" className={cn(TOUCH_TARGET)} disabled={busy || !valid}>
              Cerrar caja
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
