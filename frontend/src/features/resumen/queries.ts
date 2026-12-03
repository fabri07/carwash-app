"use client";

import { useQuery } from "@tanstack/react-query";

import { getResult } from "./service";

export const resumenKeys = {
  all: ["resumen"] as const,
  result: (from: string, to: string) => ["resumen", "result", from, to] as const,
};

/** El resultado admite hasta 366 días por pedido (contrato 7B §3). */
export const MAX_RESULT_DAYS = 366;

export function useResult(from: string, to: string, enabled: boolean) {
  return useQuery({
    queryKey: resumenKeys.result(from, to),
    queryFn: () => getResult(from, to),
    enabled,
    refetchOnWindowFocus: "always",
  });
}
