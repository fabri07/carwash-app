"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { listEmployees, listStaffPayments } from "./service";
import type { StaffPaymentStatus } from "./types";

export const empleadosKeys = {
  all: ["empleados"] as const,
  employees: (inactive: boolean) => ["empleados", "employees", inactive] as const,
  payments: (status: string, limit: number, offset: number) =>
    ["empleados", "payments", status, limit, offset] as const,
};

export function useEmployees(includeInactive: boolean) {
  return useQuery({
    queryKey: empleadosKeys.employees(includeInactive),
    queryFn: () => listEmployees(includeInactive, { limit: 200, offset: 0 }),
  });
}

export function useStaffPayments(
  status: StaffPaymentStatus | "",
  page: { limit: number; offset: number },
) {
  return useQuery({
    queryKey: empleadosKeys.payments(status, page.limit, page.offset),
    queryFn: () => listStaffPayments(status, page),
    placeholderData: keepPreviousData,
  });
}
