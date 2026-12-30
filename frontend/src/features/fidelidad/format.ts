import axios from "axios";

import { apiErrorCode, genericMessage } from "@/lib/errors";
import { formatARS } from "@/lib/money";
import { formatPercent } from "@/lib/percent";
import type { Card, EarnType, Reward, RewardKind } from "./types";

export const EARN_LABELS: Record<EarnType, string> = {
  VISITAS: "Por visitas",
  GASTO: "Por plata gastada",
};

export const KIND_LABELS: Record<RewardKind, string> = {
  SERVICIO_GRATIS: "Servicio gratis",
  PORCENTAJE: "% de descuento",
  MONTO: "$ de descuento",
  TEXTO: "Premio escrito",
};

/** «Lavado completo gratis», «20 % de descuento», «$ 5.000,00 de descuento» o el texto del premio. */
export function rewardLabel(
  reward: {
    reward_kind: RewardKind;
    reward_value: number | null;
    reward_service_id: string | null;
    reward_text: string | null;
  },
  serviceName: (id: string) => string | undefined = () => undefined,
): string {
  switch (reward.reward_kind) {
    case "SERVICIO_GRATIS": {
      const name = reward.reward_service_id && serviceName(reward.reward_service_id);
      return name ? `${name} gratis` : "Servicio gratis";
    }
    case "PORCENTAJE":
      return `${formatPercent(reward.reward_value ?? 0)} de descuento`;
    case "MONTO":
      return `${formatARS(reward.reward_value ?? 0)} de descuento`;
    case "TEXTO":
      return reward.reward_text ?? "Premio";
  }
}

/** Lo mismo para un premio ya emitido, que llama `kind` al tipo. */
export function issuedLabel(reward: Reward, serviceName?: (id: string) => string | undefined) {
  return rewardLabel({ ...reward, reward_kind: reward.kind }, serviceName);
}

export function progressLabel(card: Card): string {
  return card.earn_type === "VISITAS"
    ? `${card.progress} de ${card.threshold} visitas`
    : `${formatARS(card.progress)} de ${formatARS(card.threshold)}`;
}

export function rewardState(reward: Reward): string {
  if (reward.status === "CANJEADO") return "Canjeado";
  if (reward.status === "ANULADO") return "Anulado";
  return reward.expired ? "Vencido" : "Disponible";
}

/** `2026-12-31` → `31/12/2026`, sin pasar por `Date` (no corre de día por la zona horaria). */
export function formatDay(iso: string): string {
  return iso.slice(0, 10).split("-").reverse().join("/");
}

/** Un reenvío de algo que ya se guardó (`DUPLICATE_IDEMPOTENT`) cuenta como hecho: `null`. */
export async function once<T>(action: Promise<T>): Promise<T | null> {
  try {
    return await action;
  } catch (e) {
    if (apiErrorCode(e) === "DUPLICATE_IDEMPOTENT") return null;
    throw e;
  }
}

/** El backend explica las guardas en inglés: se traducen las que la persona puede resolver. */
const GUARDS: [RegExp, string][] = [
  [/already drawn/i, "Ese sorteo ya se hizo."],
  [/period has not finished/i, "Todavía no terminó el período del sorteo."],
  [/no participants/i, "No hay ningún cliente que participe."],
  [
    /service of the prize/i,
    "El servicio que se regalaba fue anulado: eliminá el sorteo y creá otro.",
  ],
  [/has expired/i, "El premio está vencido."],
  [/another customer/i, "Ese premio es de otro cliente."],
  [
    /already paid/i,
    "Ya se cobró más de lo que queda con el premio: primero devolvé la diferencia.",
  ],
  [/already has a reward/i, "El trabajo ya tiene un premio."],
  [/not DISPONIBLE/i, "El premio ya se usó o se anuló."],
  [/free service is not|does not apply/i, "El premio no vale para los servicios de este trabajo."],
  [/remove the reward/i, "Primero quitá el premio para cambiar el cliente."],
  [/one adjustment fills/i, "Es demasiado para un solo ajuste."],
  [/no stamps to remove/i, "No tiene sellos para quitar en esa promo."],
  [/cannot be in the past/i, "El vencimiento no puede ser una fecha pasada."],
];

export function loyaltyError(e: unknown): string {
  if (apiErrorCode(e) === "NOT_FOUND") return "No se encontró. Revisá el código o recargá.";
  if (axios.isAxiosError(e) && e.response?.status === 422) {
    const message = String(
      (e.response.data as { detail?: { message?: string } } | undefined)?.detail?.message ?? "",
    );
    const known = GUARDS.find(([pattern]) => pattern.test(message));
    if (known) return known[1];
  }
  return genericMessage(e);
}
