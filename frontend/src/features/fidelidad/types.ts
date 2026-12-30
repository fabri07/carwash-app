import type { components, operations } from "@/types/api.generated";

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
export type Raffle = S["RaffleResponse"];
export type RaffleCreate = S["RaffleCreateBody"];
export type Participant = S["ParticipantResponse"];

type Query<K extends keyof operations> = NonNullable<operations[K]["parameters"]["query"]>;
export type CustomerFilter = NonNullable<
  Query<"list_loyalty_customers_v1_loyalty_customers_get">["filter"]
>;
export type RewardFilter = NonNullable<Query<"list_rewards_v1_loyalty_rewards_get">["status"]>;

export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}
