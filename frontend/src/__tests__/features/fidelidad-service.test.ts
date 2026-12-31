/** 7C.2 — Qué pide cada función de fidelidad: ruta, cuerpo y `Idempotency-Key`. */
import * as service from "@/features/fidelidad/service";
import { api } from "@/lib/api";

jest.mock("@/lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() },
}));

const http = jest.mocked(api);
const key = { headers: { "Idempotency-Key": "k" } };

beforeEach(() => {
  jest.clearAllMocks();
  for (const fn of [http.get, http.post, http.patch]) fn.mockResolvedValue({ data: {} });
});

it("lecturas", async () => {
  const page = { limit: 25, offset: 0 };
  const range = { from: "2026-12-01", to: "2026-12-23" };
  await service.listPromos(page);
  await service.listLoyaltyCustomers({ ...page, filter: "A_UNO" });
  await service.listRewards(page);
  await service.getSummary(range);
  await service.getStampedJobs({ ...range, ...page });
  await service.getCustomerLoyalty("c1");
  expect(http.get.mock.calls.map((c) => c[0])).toEqual([
    "/loyalty/promos",
    "/loyalty/customers",
    "/loyalty/rewards",
    "/loyalty/summary",
    "/loyalty/summary/jobs",
    "/customers/c1/loyalty",
  ]);
});

it("altas y acciones llevan su clave", async () => {
  const body = { promo_id: "p1", delta: 1, reason: "x" };
  await service.createPromo({} as never, "k");
  await service.grantReward({} as never, "k");
  await service.voidReward("r1", "x", "k");
  await service.adjustStamps("c1", body, "k");
  expect(http.post.mock.calls).toEqual([
    ["/loyalty/promos", {}, key],
    ["/loyalty/rewards", {}, key],
    ["/loyalty/rewards/r1/void", { reason: "x" }, key],
    ["/customers/c1/loyalty/adjust", body, key],
  ]);
});

it("las acciones del trabajo llevan la hora del toque", async () => {
  const stamped = (extra: object) =>
    expect.objectContaining({ ...extra, occurred_at: expect.any(String) });
  await service.applyReward("j1", { code: "A" }, "k");
  await service.removeReward("j1", null, "k");
  const who = { name: "Cliente Prueba", whatsapp_consent: false };
  await service.assignCustomer("j1", who, "k");
  expect(http.post.mock.calls).toEqual([
    ["/jobs/j1/reward", stamped({ code: "A" }), key],
    ["/jobs/j1/reward/remove", stamped({ reason: null }), key],
    ["/jobs/j1/customer", stamped({ name: "Cliente Prueba" }), key],
  ]);
});

it("editar, apagar, eliminar y recalcular", async () => {
  await service.updatePromo("p1", {} as never);
  await service.setPromoActive("p1", true);
  await service.setPromoActive("p1", false);
  await service.deletePromo("p1");
  await service.recalculateStamps("c1");
  expect(http.patch).toHaveBeenCalledWith("/loyalty/promos/p1", {});
  expect(http.post.mock.calls.map((c) => c[0])).toEqual([
    "/loyalty/promos/p1/activate",
    "/loyalty/promos/p1/deactivate",
    "/loyalty/promos/p1/delete",
    "/customers/c1/loyalty/recalculate",
  ]);
});
