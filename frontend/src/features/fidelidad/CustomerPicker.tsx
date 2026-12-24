"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useCustomerSearch } from "@/features/clientes/queries";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";

/** Buscar un cliente por nombre, teléfono o patente y elegirlo (pide `CLIENTES_VER`). */
export function CustomerPicker({
  selected,
  onPick,
  onClear,
  label = "Buscar cliente",
}: {
  selected: string | null;
  onPick: (id: string, name: string) => void;
  onClear: () => void;
  label?: string;
}) {
  const [text, setText] = useState("");
  const q = useDebouncedValue(text, 300);
  const results = useCustomerSearch(q, 0, 5);

  if (selected !== null) {
    return (
      <p className="flex items-center justify-between gap-2 text-sm">
        <span>Cliente: {selected}</span>
        <Button type="button" variant="outline" onClick={onClear}>
          Cambiar
        </Button>
      </p>
    );
  }
  return (
    <div className="space-y-2">
      <Label htmlFor="buscar-cliente">{label}</Label>
      <Input
        id="buscar-cliente"
        autoComplete="off"
        value={text}
        onChange={(e) => setText(e.target.value)}
      />
      {q.trim() && results.isPlaceholderData && (
        <p className="text-sm text-muted-foreground">Buscando…</p>
      )}
      {q.trim() && !results.isPlaceholderData && (
        <ul className="space-y-1">
          {results.data?.items.map((c) => (
            <li key={c.id}>
              <Button
                type="button"
                variant="outline"
                className="w-full justify-start"
                onClick={() => onPick(c.id, c.name)}
              >
                {c.name}
              </Button>
            </li>
          ))}
          {results.data?.items.length === 0 && (
            <li className="text-sm text-muted-foreground">No hay clientes con eso.</li>
          )}
        </ul>
      )}
    </div>
  );
}
