import { api } from "@/lib/api";
import type { Job } from "@/features/operacion/types";
import type { PageParams } from "@/services/pagination";
import type {
  AssignCustomer,
  CustomerFilter,
  CustomerLoyalty,
  GrantReward,
  LoyaltyCustomer,
  Page,
  Participant,
  Promo,
  PromoCreate,
  PromoPatch,
  Raffle,
  RaffleCreate,
  Reward,
  RewardFilter,
  StampedJobs,
  Summary,
} from "./types";

/**
 * Fidelidad (FASE-7C-CONTRATO §4). Todo va en línea, no por la cola offline: el canje necesita señal
 * (D7C-10) y configurar o regalar no es parte de operar un lavado.
 */
const withKey = (key: string) => ({ headers: { "Idempotency-Key": key } });

export interface Range {
  from: string;
  to: string;
}

export async function listPromos(params: PageParams): Promise<Page<Promo>> {
  return (await api.get<Page<Promo>>("/loyalty/promos", { params })).data;
}

export async function createPromo(body: PromoCreate, key: string): Promise<Promo> {
  return (await api.post<Promo>("/loyalty/promos", body, withKey(key))).data;
}

export async function updatePromo(id: string, body: PromoPatch): Promise<Promo> {
  return (await api.patch<Promo>(`/loyalty/promos/${id}`, body)).data;
}

export async function setPromoActive(id: string, active: boolean): Promise<Promo> {
  const action = active ? "activate" : "deactivate";
  return (await api.post<Promo>(`/loyalty/promos/${id}/${action}`)).data;
}

export async function deletePromo(id: string): Promise<void> {
  await api.post(`/loyalty/promos/${id}/delete`);
}

export async function listLoyaltyCustomers(
  params: PageParams & {
    filter: CustomerFilter;
    promo_id?: string;
    from?: string;
    to?: string;
    days?: number;
  },
): Promise<Page<LoyaltyCustomer>> {
  return (await api.get<Page<LoyaltyCustomer>>("/loyalty/customers", { params })).data;
}

export async function listRewards(
  params: PageParams & { status?: RewardFilter; promo_id?: string; from?: string; to?: string },
): Promise<Page<Reward>> {
  return (await api.get<Page<Reward>>("/loyalty/rewards", { params })).data;
}

export async function grantReward(body: GrantReward, key: string): Promise<Reward> {
  return (await api.post<Reward>("/loyalty/rewards", body, withKey(key))).data;
}

export async function voidReward(id: string, reason: string, key: string): Promise<Reward> {
  return (await api.post<Reward>(`/loyalty/rewards/${id}/void`, { reason }, withKey(key))).data;
}

export async function getSummary(params: Range & { promo_id?: string }): Promise<Summary> {
  return (await api.get<Summary>("/loyalty/summary", { params })).data;
}

export async function getStampedJobs(
  params: Range & PageParams & { promo_id?: string },
): Promise<StampedJobs> {
  return (await api.get<StampedJobs>("/loyalty/summary/jobs", { params })).data;
}

export async function getCustomerLoyalty(customerId: string): Promise<CustomerLoyalty> {
  return (await api.get<CustomerLoyalty>(`/customers/${customerId}/loyalty`)).data;
}

export async function adjustStamps(
  customerId: string,
  body: { promo_id: string; delta: number; reason: string },
  key: string,
): Promise<void> {
  await api.post(`/customers/${customerId}/loyalty/adjust`, body, withKey(key));
}

export async function recalculateStamps(customerId: string): Promise<void> {
  await api.post(`/customers/${customerId}/loyalty/recalculate`);
}

export async function applyReward(
  jobId: string,
  choice: { code: string } | { reward_id: string },
  key: string,
): Promise<Job> {
  const body = { ...choice, occurred_at: new Date().toISOString() };
  return (await api.post<Job>(`/jobs/${jobId}/reward`, body, withKey(key))).data;
}

export async function removeReward(
  jobId: string,
  reason: string | null,
  key: string,
): Promise<Job> {
  const body = { reason, occurred_at: new Date().toISOString() };
  return (await api.post<Job>(`/jobs/${jobId}/reward/remove`, body, withKey(key))).data;
}

export async function assignCustomer(
  jobId: string,
  who: Omit<AssignCustomer, "occurred_at">,
  key: string,
): Promise<Job> {
  const body = { ...who, occurred_at: new Date().toISOString() };
  return (await api.post<Job>(`/jobs/${jobId}/customer`, body, withKey(key))).data;
}

export async function listRaffles(params: PageParams): Promise<Page<Raffle>> {
  return (await api.get<Page<Raffle>>("/loyalty/raffles", { params })).data;
}

export async function createRaffle(body: RaffleCreate, key: string): Promise<Raffle> {
  return (await api.post<Raffle>("/loyalty/raffles", body, withKey(key))).data;
}

export async function listParticipants(id: string, params: PageParams): Promise<Page<Participant>> {
  return (await api.get<Page<Participant>>(`/loyalty/raffles/${id}/entries`, { params })).data;
}

export async function drawRaffle(id: string, key: string): Promise<Raffle> {
  return (await api.post<Raffle>(`/loyalty/raffles/${id}/draw`, undefined, withKey(key))).data;
}

export async function deleteRaffle(id: string): Promise<void> {
  await api.post(`/loyalty/raffles/${id}/delete`);
}
