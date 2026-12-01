"use client";

import { ChevronLeft, ChevronRight } from "lucide-react";

import { Button } from "@/components/ui/button";

interface PagerProps {
  total: number;
  limit: number;
  offset: number;
  shown: number;
  onOffset: (offset: number) => void;
}

/** Paginación del servidor: "Mostrando 1–25 de 80" y anterior/siguiente de 44 px. */
export function Pager({ total, limit, offset, shown, onOffset }: PagerProps) {
  if (total === 0) return null;
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-muted-foreground">
      <p aria-live="polite">
        Mostrando {offset + 1}–{offset + shown} de {total}
      </p>
      <div className="flex items-center gap-2">
        <Button
          type="button"
          variant="outline"
          size="icon"
          aria-label="Página anterior"
          disabled={offset === 0}
          onClick={() => onOffset(Math.max(0, offset - limit))}
        >
          <ChevronLeft />
        </Button>
        <Button
          type="button"
          variant="outline"
          size="icon"
          aria-label="Página siguiente"
          disabled={offset + shown >= total}
          onClick={() => onOffset(offset + limit)}
        >
          <ChevronRight />
        </Button>
      </div>
    </div>
  );
}
