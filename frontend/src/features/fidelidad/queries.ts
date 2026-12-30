"use client";

import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";

import {
  getCustomerLoyalty,
  getStampedJobs,
  getSummary,
  listLoyaltyCustomers,
  listParticipants,
  listPromos,
  listRaffles,
  listRewards,
  type Range,
} from "./service";

export const fidelidadKeys = {
  all: ["fidelidad"] as const,
  list: (kind: string, params: unknown) => ["fidelidad", kind, params] as const,
};

export const PAGE_SIZE = 25;

/** Las promos son solo del dueño (`GET /loyalty/promos`): con otra sesión no se consultan. */
export function usePromos(offset = 0, limit = 200, enabled = true) {
  return useQuery({
    queryKey: fidelidadKeys.list("promos", { offset, limit }),
    queryFn: () => listPromos({ offset, limit }),
    placeholderData: keepPreviousData,
    enabled,
  });
}

export function useSummary(params: Range & { promo_id?: string }, enabled: boolean) {
  return useQuery({
    queryKey: fidelidadKeys.list("summary", params),
    queryFn: () => getSummary(params),
    enabled,
  });
}

export function useStampedJobs(params: Parameters<typeof getStampedJobs>[0]) {
  return useQuery({
    queryKey: fidelidadKeys.list("stamped", params),
    queryFn: () => getStampedJobs(params),
    placeholderData: keepPreviousData,
  });
}

export function useLoyaltyCustomers(params: Parameters<typeof listLoyaltyCustomers>[0]) {
  return useQuery({
    queryKey: fidelidadKeys.list("customers", params),
    queryFn: () => listLoyaltyCustomers(params),
    placeholderData: keepPreviousData,
  });
}

export function useRewards(params: Parameters<typeof listRewards>[0]) {
  return useQuery({
    queryKey: fidelidadKeys.list("rewards", params),
    queryFn: () => listRewards(params),
    placeholderData: keepPreviousData,
  });
}

export function useCustomerLoyalty(customerId: string | null) {
  return useQuery({
    queryKey: fidelidadKeys.list("card", customerId),
    queryFn: () => getCustomerLoyalty(customerId as string),
    enabled: customerId !== null,
  });
}

export function useRaffles(offset: number) {
  return useQuery({
    queryKey: fidelidadKeys.list("raffles", { offset }),
    queryFn: () => listRaffles({ offset, limit: PAGE_SIZE }),
    placeholderData: keepPreviousData,
  });
}

export function useParticipants(raffleId: string, offset: number) {
  return useQuery({
    queryKey: fidelidadKeys.list("participants", { raffleId, offset }),
    queryFn: () => listParticipants(raffleId, { offset, limit: PAGE_SIZE }),
    placeholderData: keepPreviousData,
  });
}

/** Cualquier cambio de fidelidad mueve a la vez tarjetas, premios y resumen: se relee todo. */
export function useRefreshLoyalty() {
  const queryClient = useQueryClient();
  return () => queryClient.invalidateQueries({ queryKey: fidelidadKeys.all });
}
