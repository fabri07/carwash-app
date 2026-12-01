"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { customerHistory, getCustomer, searchCustomers } from "./service";

export const clientesKeys = {
  all: ["clientes"] as const,
  search: (q: string, offset: number, limit: number) =>
    ["clientes", "search", { q, offset, limit }] as const,
  card: (id: string) => ["clientes", "card", id] as const,
  history: (id: string, offset: number, limit: number) =>
    ["clientes", "history", id, { offset, limit }] as const,
};

export function useCustomerSearch(q: string, offset: number, limit: number) {
  return useQuery({
    queryKey: clientesKeys.search(q, offset, limit),
    queryFn: () => searchCustomers({ q, offset, limit }),
    placeholderData: keepPreviousData,
  });
}

export function useCustomer(id: string) {
  return useQuery({ queryKey: clientesKeys.card(id), queryFn: () => getCustomer(id) });
}

export function useCustomerHistory(id: string, offset: number, limit: number) {
  return useQuery({
    queryKey: clientesKeys.history(id, offset, limit),
    queryFn: () => customerHistory(id, { offset, limit }),
    placeholderData: keepPreviousData,
  });
}
