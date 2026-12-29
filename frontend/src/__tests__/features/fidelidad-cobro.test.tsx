/**
 * 7C.2, hallazgos del T3: el cobro y la fidelidad de la misma pantalla no se pisan.
 */
import { act, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";

import * as fidelidad from "@/features/fidelidad/service";
import { JobPageClient } from "@/features/operacion/JobPageClient";
import * as operacion from "@/features/operacion/service";
import type { Job } from "@/features/operacion/types";
import { useAuthStore } from "@/stores/authStore";
import { useOfflineQueueStore } from "@/stores/offlineQueueStore";

jest.mock("next/navigation", () => ({
  useRouter: () => ({ push: jest.fn(), replace: jest.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));
jest.mock("@/features/fidelidad/service");
jest.mock("@/features/operacion/service");
jest.mock("@/services/catalog.service", () => ({
  servicesApi: { list: jest.fn().mockResolvedValue({ items: [], total: 0 }) },
}));
jest.mock("@/services/config.service", () => ({
  getSettings: jest.fn().mockResolvedValue({ timezone: "America/Argentina/Cordoba" }),
  resourcesApi: { list: jest.fn() },
  paymentMethodsApi: {
    list: jest.fn().mockResolvedValue({
      items: [{ id: "m1", label: "Efectivo", for_income: true, system_code: "EFECTIVO" }],
      total: 1,
    }),
  },
  vehicleSizesApi: { list: jest.fn() },
}));

const api = jest.mocked(fidelidad);
const ops = jest.mocked(operacion);

const job = {
  id: "j1",
  status: "FINALIZADO",
  arrived_at: "2030-11-25T13:00:00Z",
  scheduled_at: null,
  cancel_delay_from: null,
  customer: { id: "c1", name: "Cliente Demo" },
  services: [],
  payments: [],
  inspection: null,
  reward: null,
  reward_discount_cents: 0,
  total_cents: 2_000_000,
  balance_due_cents: 2_000_000,
} as unknown as Job;

beforeEach(() => {
  jest.clearAllMocks();
  useOfflineQueueStore.setState({ items: [], failed: [] });
  useAuthStore.setState({
    user: {
      id: "u1",
      email: "dueno@example.com",
      username: null,
      role: "OWNER",
      tenant_id: "t1",
      permission_profile_id: null,
    },
    permissions: [],
    permissionsLoaded: true,
  });
  ops.getJob.mockResolvedValue(job);
  ops.listJobEvents.mockResolvedValue({ items: [], total: 0, has_more: false } as never);
  api.getCustomerLoyalty.mockResolvedValue({ cards: [], rewards: [] });
});

function renderJob() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <JobPageClient id="j1" />
    </QueryClientProvider>,
  );
  return qc;
}

it("con un canje en camino no se puede cobrar", async () => {
  api.applyReward.mockReturnValue(new Promise(() => undefined));
  renderJob();
  await userEvent.click(await screen.findByRole("button", { name: /^COBRAR \$/ }));
  const confirm = screen.getByRole("button", { name: /CONFIRMAR COBRO/ });
  expect(confirm).toBeEnabled();
  await userEvent.type(screen.getByLabelText("Código de premio o vale"), "abc");
  await userEvent.click(screen.getByRole("button", { name: "Canjear" }));
  expect(confirm).toBeDisabled();
});

it("cobrar deja la fidelidad para releer", async () => {
  ops.recordPayment.mockResolvedValue({ ...job, status: "COBRADO", balance_due_cents: 0 } as Job);
  const qc = renderJob();
  const other = ["fidelidad", "card", "otro"];
  qc.setQueryData(other, { cards: [], rewards: [] });
  await userEvent.click(await screen.findByRole("button", { name: /^COBRAR \$/ }));
  await userEvent.click(screen.getByRole("button", { name: /CONFIRMAR COBRO/ }));
  await waitFor(() => expect(qc.getQueryState(other)?.isInvalidated).toBe(true));
});

it("si se corta la señal con el canje en camino, se puede cobrar (cola offline)", async () => {
  api.applyReward.mockReturnValue(new Promise(() => undefined));
  renderJob();
  await userEvent.click(await screen.findByRole("button", { name: /^COBRAR \$/ }));
  await userEvent.type(screen.getByLabelText("Código de premio o vale"), "abc");
  await userEvent.click(screen.getByRole("button", { name: "Canjear" }));
  Object.defineProperty(navigator, "onLine", { configurable: true, get: () => false });
  act(() => void window.dispatchEvent(new Event("offline")));
  expect(screen.getByRole("button", { name: /CONFIRMAR COBRO/ })).toBeEnabled();
  Object.defineProperty(navigator, "onLine", { configurable: true, get: () => true });
});
