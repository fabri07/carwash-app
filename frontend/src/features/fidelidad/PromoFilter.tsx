"use client";

import { useId } from "react";

import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { useIsOwner } from "@/hooks/usePermission";
import { usePromos } from "./queries";

/** Filtrar por promo. La lista de promos es solo del dueño: a otra sesión no se le muestra. */
export function PromoFilter({
  value,
  onChange,
}: {
  value: string;
  onChange: (id: string) => void;
}) {
  const id = useId();
  const isOwner = useIsOwner();
  const promos = usePromos(0, 200, isOwner);
  if (!isOwner) return null;
  return (
    <div className="space-y-1">
      <Label htmlFor={id}>Promo</Label>
      <NativeSelect id={id} value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">Todas</option>
        {promos.data?.items.map((p) => (
          <option key={p.id} value={p.id}>
            {p.name}
          </option>
        ))}
      </NativeSelect>
    </div>
  );
}
