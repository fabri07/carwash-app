"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { listExpenseCategories, listExpenses, listWithdrawals } from "./service";
import type { RangeFilters } from "./types";

/** Todo cuelga de `["gastos", …]`; un gasto o un retiro también mueven la caja y el resumen. */
export const gastosKeys = {
  all: ["gastos"] as const,
  list: (f: RangeFilters, limit: number, offset: number) =>
    ["gastos", "list", f, limit, offset] as const,
  categories: ["gastos", "categories"] as const,
  withdrawals: (f: RangeFilters, limit: number, offset: number) =>
    ["gastos", "withdrawals", f, limit, offset] as const,
};

/** Las listas por fechas admiten 93 días por pedido (contrato 7B §5). */
export const MAX_LIST_DAYS = 93;

export function useExpenses(f: RangeFilters, page: { limit: number; offset: number }) {
  return useQuery({
    queryKey: gastosKeys.list(f, page.limit, page.offset),
    queryFn: () => listExpenses(f, page),
    placeholderData: keepPreviousData,
  });
}

/** Categorías ya usadas: alimentan la sugerencia del campo (texto libre, D7B-2). */
export function useExpenseCategories() {
  return useQuery({
    queryKey: gastosKeys.categories,
    queryFn: () => listExpenseCategories({ limit: 200, offset: 0 }),
  });
}

export function useWithdrawals(
  f: RangeFilters,
  page: { limit: number; offset: number },
  enabled: boolean,
) {
  return useQuery({
    queryKey: gastosKeys.withdrawals(f, page.limit, page.offset),
    queryFn: () => listWithdrawals(f, page),
    enabled,
    placeholderData: keepPreviousData,
  });
}
