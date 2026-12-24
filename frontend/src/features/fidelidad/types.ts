import type { components } from "@/types/api.generated";

type S = components["schemas"];

export type Promo = S["PromoResponse"];
export type PromoCreate = S["PromoCreateBody"];
export type PromoPatch = S["PromoPatchBody"];
export type Rule = S["RuleBody"];
export type EarnType = S["EarnType"];
export type RewardKind = S["RewardKind"];
export type Reward = S["RewardResponse"];
export type Card = S["CardResponse"];
export type CustomerLoyalty = S["CustomerLoyaltyResponse"];
export type LoyaltyCustomer = S["LoyaltyCustomerResponse"];
export type Summary = S["SummaryResponse"];
export type StampedJobs = S["StampedJobsResponse"];
export type GrantReward = S["GrantRewardBody"];
export type AssignCustomer = S["AssignCustomerBody"];

export type CustomerFilter =
  "TODOS" | "CON_TARJETA" | "A_UNO" | "VISITARON" | "VUELVEN" | "INACTIVOS" | "POR_VENCER";
export type RewardFilter = "DISPONIBLE" | "CANJEADO" | "ANULADO" | "VENCIDO";

export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}
