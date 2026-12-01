"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { getCashDay, getTips, listDebts, listMovements } from "./service";
import type { MovementFilters } from "./types";

/** Todo cuelga de `["caja", …]`: un cobro o un cierre los invalida juntos. */
export const cajaKeys = {
  all: ["caja"] as const,
  day: (date: string) => ["caja", "day", date] as const,
  movements: (f: MovementFilters, limit: number, offset: number) =>
    ["caja", "movements", f, limit, offset] as const,
  tips: (from: string, to: string) => ["caja", "tips", from, to] as const,
  debts: (limit: number, offset: number) => ["caja", "debts", limit, offset] as const,
};

/** El libro admite como máximo 93 días por pedido (contrato §3.2). */
export const MAX_RANGE_DAYS = 93;

export function useCashDay(date: string) {
  return useQuery({
    queryKey: cajaKeys.day(date),
    queryFn: () => getCashDay(date),
    enabled: Boolean(date),
    refetchOnWindowFocus: "always",
  });
}

export function useMovements(
  filters: MovementFilters,
  page: { limit: number; offset: number },
  enabled: boolean,
) {
  return useQuery({
    queryKey: cajaKeys.movements(filters, page.limit, page.offset),
    queryFn: () => listMovements(filters, page),
    enabled,
    placeholderData: keepPreviousData,
  });
}

export function useTips(from: string, to: string, enabled: boolean) {
  return useQuery({
    queryKey: cajaKeys.tips(from, to),
    queryFn: () => getTips(from, to),
    enabled,
  });
}

export function useDebts(page: { limit: number; offset: number }) {
  return useQuery({
    queryKey: cajaKeys.debts(page.limit, page.offset),
    queryFn: () => listDebts(page),
    placeholderData: keepPreviousData,
  });
}
