import { z } from "zod";

import { bpsToInput, inputToBps } from "@/lib/percent";
import type {
  GrantReward,
  Promo,
  PromoCreate,
  PromoPatch,
  RaffleCreate,
  RewardKind,
  Rule,
} from "./types";

/** Un premio se describe igual en la regla de una promo y en un regalo a mano. */
const rewardShape = {
  reward_kind: z.enum(["SERVICIO_GRATIS", "PORCENTAJE", "MONTO", "TEXTO"]),
  reward_percent: z.string(),
  reward_amount: z.number().nullable(),
  reward_service_id: z.string(),
  reward_text: z.string().trim().max(120, "Hasta 120 caracteres"),
};

interface RewardInput {
  reward_kind: RewardKind;
  reward_percent: string;
  reward_amount: number | null;
  reward_service_id: string;
  reward_text: string;
}

function checkReward(v: RewardInput, ctx: z.RefinementCtx) {
  const fail = (path: keyof RewardInput, message: string) =>
    ctx.addIssue({ code: "custom", path: [path], message });
  if (v.reward_kind === "PORCENTAJE") {
    const bps = inputToBps(v.reward_percent);
    if (bps === null || bps <= 0 || bps > 10_000) fail("reward_percent", "Entre 0,01 % y 100 %");
  }
  if (v.reward_kind === "MONTO" && !(v.reward_amount && v.reward_amount > 0)) {
    fail("reward_amount", "Poné un importe mayor a cero");
  }
  if (v.reward_kind === "SERVICIO_GRATIS" && !v.reward_service_id) {
    fail("reward_service_id", "Elegí el servicio");
  }
  if (v.reward_kind === "TEXTO" && !v.reward_text.trim()) fail("reward_text", "Escribí el premio");
}

/** El premio que viaja: solo el dato que corresponde al tipo elegido; el resto, `null`. */
export function rewardValue(v: RewardInput) {
  return {
    value:
      v.reward_kind === "PORCENTAJE"
        ? inputToBps(v.reward_percent)
        : v.reward_kind === "MONTO"
          ? v.reward_amount
          : null,
    service_id: v.reward_kind === "SERVICIO_GRATIS" ? v.reward_service_id : null,
    text: v.reward_kind === "TEXTO" ? v.reward_text.trim() : null,
  };
}

/** Días de vencimiento: vacío = no vence. */
const days = z
  .string()
  .trim()
  .refine((v) => v === "" || (/^\d{1,4}$/.test(v) && +v >= 1 && +v <= 3650), "Entre 1 y 3650 días");

export const promoSchema = z
  .object({
    name: z.string().trim().min(1, "Poné un nombre").max(60, "Hasta 60 caracteres"),
    earn_type: z.enum(["VISITAS", "GASTO"]),
    visits: z.string().trim(),
    amount: z.number().nullable(),
    service_ids: z.array(z.string()),
    card_days: days,
    reward_days: days,
    active: z.boolean(),
    ...rewardShape,
  })
  .superRefine((v, ctx) => {
    if (v.earn_type === "VISITAS" && !(/^\d{1,4}$/.test(v.visits) && +v.visits >= 1)) {
      ctx.addIssue({ code: "custom", path: ["visits"], message: "Poné cuántas visitas" });
    }
    if (v.earn_type === "GASTO" && !(v.amount && v.amount > 0)) {
      ctx.addIssue({ code: "custom", path: ["amount"], message: "Poné cuánta plata" });
    }
    checkReward(v, ctx);
  });

export type PromoInput = z.infer<typeof promoSchema>;

export function promoDefaults(promo?: Promo): PromoInput {
  const rule = promo?.rule;
  const spend = promo?.earn_type === "GASTO";
  return {
    name: promo?.name ?? "",
    earn_type: promo?.earn_type ?? "VISITAS",
    visits: rule && !spend ? String(rule.threshold) : "",
    amount: rule && spend ? rule.threshold : null,
    service_ids: rule?.service_ids ?? [],
    card_days: rule?.card_days ? String(rule.card_days) : "",
    reward_days: rule?.reward_days ? String(rule.reward_days) : "",
    active: true,
    reward_kind: rule?.reward_kind ?? "SERVICIO_GRATIS",
    reward_percent:
      rule?.reward_kind === "PORCENTAJE" && rule.reward_value ? bpsToInput(rule.reward_value) : "",
    reward_amount: rule?.reward_kind === "MONTO" ? rule.reward_value : null,
    reward_service_id: rule?.reward_service_id ?? "",
    reward_text: rule?.reward_text ?? "",
  };
}

function toRule(v: PromoInput): Rule {
  const reward = rewardValue(v);
  return {
    threshold: v.earn_type === "VISITAS" ? Number(v.visits) : (v.amount as number),
    service_ids: v.service_ids,
    card_days: v.card_days ? Number(v.card_days) : null,
    reward_days: v.reward_days ? Number(v.reward_days) : null,
    reward_kind: v.reward_kind,
    reward_value: reward.value,
    reward_service_id: reward.service_id,
    reward_text: reward.text,
  };
}

export function toPromoCreate(v: PromoInput): PromoCreate {
  return { name: v.name.trim(), earn_type: v.earn_type, rule: toRule(v), active: v.active };
}

export function toPromoPatch(v: PromoInput): PromoPatch {
  return { name: v.name.trim(), rule: toRule(v) };
}

export const grantSchema = z
  .object({
    customer_id: z.string(),
    transferable: z.boolean(),
    expires_on: z.string(),
    reason: z.string().trim().min(1, "Escribí el motivo").max(200, "Hasta 200 caracteres"),
    ...rewardShape,
  })
  .superRefine((v, ctx) => {
    if (!v.customer_id && !v.transferable) {
      ctx.addIssue({
        code: "custom",
        path: ["customer_id"],
        message: "Elegí un cliente o hacelo un vale",
      });
    }
    checkReward(v, ctx);
  });

export type GrantInput = z.infer<typeof grantSchema>;

export function grantDefaults(customerId = ""): GrantInput {
  return {
    customer_id: customerId,
    transferable: false,
    expires_on: "",
    reason: "",
    reward_kind: "SERVICIO_GRATIS",
    reward_percent: "",
    reward_amount: null,
    reward_service_id: "",
    reward_text: "",
  };
}

export function toGrant(v: GrantInput): GrantReward {
  return {
    customer_id: v.customer_id || null,
    transferable: v.transferable,
    kind: v.reward_kind,
    ...rewardValue(v),
    expires_on: v.expires_on || null,
    reason: v.reason.trim(),
  };
}

export const raffleSchema = z
  .object({
    name: z.string().trim().min(1, "Poné un nombre").max(60, "Hasta 60 caracteres"),
    date_from: z.string().min(1, "Elegí la fecha"),
    date_to: z.string().min(1, "Elegí la fecha"),
    min_visits: z
      .string()
      .trim()
      .refine((v) => /^\d{1,4}$/.test(v) && +v >= 1, "Poné cuántas visitas"),
    reward_days: days,
    ...rewardShape,
  })
  .superRefine((v, ctx) => {
    const issue = (path: "date_from" | "date_to", message: string) =>
      ctx.addIssue({ code: "custom", path: [path], message });
    // Los mismos topes que el backend: un año de rango, entre 2000 y 2200.
    for (const field of ["date_from", "date_to"] as const) {
      if (
        v[field] &&
        (!/^\d{4}-/.test(v[field]) || v[field] < "2000-01-01" || v[field] > "2200-12-31")
      ) {
        issue(field, "Revisá el año");
      }
    }
    if (v.date_from && v.date_to) {
      if (v.date_to < v.date_from) issue("date_to", "No puede ser antes del «Desde»");
      else if ((Date.parse(v.date_to) - Date.parse(v.date_from)) / 86_400_000 >= 366) {
        issue("date_to", "El período puede tener hasta un año");
      }
    }
    checkReward(v, ctx);
  });

export type RaffleInput = z.infer<typeof raffleSchema>;

export const raffleDefaults: RaffleInput = {
  name: "",
  date_from: "",
  date_to: "",
  min_visits: "",
  reward_days: "",
  reward_kind: "SERVICIO_GRATIS",
  reward_percent: "",
  reward_amount: null,
  reward_service_id: "",
  reward_text: "",
};

export function toRaffle(v: RaffleInput): RaffleCreate {
  const reward = rewardValue(v);
  return {
    name: v.name.trim(),
    date_from: v.date_from,
    date_to: v.date_to,
    min_visits: Number(v.min_visits),
    reward_days: v.reward_days ? Number(v.reward_days) : null,
    reward_kind: v.reward_kind,
    reward_value: reward.value,
    reward_service_id: reward.service_id,
    reward_text: reward.text,
  };
}
