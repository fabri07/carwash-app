"use client";

import { useServices } from "@/features/catalogo/queries";
import type { Service } from "@/types/api";

/** Todos los servicios del negocio (tope del backend: 200), para elegir y para nombrar premios. */
export function useAllServices(): Service[] {
  return useServices({ limit: 200, offset: 0 }).data?.items ?? [];
}
