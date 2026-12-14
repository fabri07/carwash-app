/**
 * El candado de vaciado es global, pero cada montaje conoce solo sus tipos: con gastos en el layout
 * y operación en la pantalla, el que arrancaba primero salteaba lo del otro y nadie lo mandaba.
 */
import { act, renderHook } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { useOfflineSubmit, type OfflineHandlers } from "@/hooks/useOfflineSubmit";
import { useAuthStore } from "@/stores/authStore";
import { useOfflineQueueStore } from "@/stores/offlineQueueStore";

function setOnline(value: boolean) {
  Object.defineProperty(navigator, "onLine", { configurable: true, get: () => value });
}

const enqueued = (id: string, kind: string) => ({
  id,
  userId: "u1",
  tenantId: "t1",
  kind,
  payload: { id },
  createdAt: "2026-01-01T00:00:00Z",
  attempts: 0,
});

function mount() {
  const gasto = jest.fn().mockResolvedValue({});
  const lavado = jest.fn().mockResolvedValue({});
  const layout: OfflineHandlers = { gasto: { post: gasto } };
  const pantalla: OfflineHandlers = { lavado: { post: lavado } };
  const qc = new QueryClient();
  const hook = renderHook(
    () => {
      useOfflineSubmit({ handlers: layout, autoSync: true });
      useOfflineSubmit({ handlers: pantalla, autoSync: true });
    },
    {
      wrapper: ({ children }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>,
    },
  );
  return { ...hook, gasto, lavado };
}

const settle = () => act(() => new Promise<void>((r) => setTimeout(r, 0)));
const queue = () => [enqueued("a", "lavado"), enqueued("b", "gasto"), enqueued("c", "lavado")];

beforeEach(() => {
  useAuthStore.setState({
    user: {
      id: "u1",
      email: "a@x.com",
      role: "OWNER",
      tenant_id: "t1",
      username: null,
      permission_profile_id: null,
    },
    tenant: { id: "t1", name: "L" },
  });
  useOfflineQueueStore.setState({ items: [], failed: [], conflicts: [] });
});
afterEach(() => setOnline(true));

it("al volver la señal sale todo, lo de cada pantalla montada", async () => {
  setOnline(false);
  const { gasto, lavado } = mount();
  await settle();
  act(() => useOfflineQueueStore.setState({ items: queue() }));
  setOnline(true);
  act(() => void window.dispatchEvent(new Event("online")));
  await settle();
  expect(lavado.mock.calls.map((c) => c[1])).toEqual(["a", "c"]);
  expect(gasto).toHaveBeenCalledTimes(1);
  expect(useOfflineQueueStore.getState().items).toEqual([]);
});

it("al abrir la app con cola pendiente sale todo aunque monten a la vez", async () => {
  useOfflineQueueStore.setState({ items: queue() });
  const { gasto, lavado } = mount();
  await settle();
  expect(lavado).toHaveBeenCalledTimes(2);
  expect(gasto).toHaveBeenCalledTimes(1);
});

it("lo de una pantalla que ya no está montada queda en la cola", async () => {
  const { unmount } = mount();
  await settle();
  unmount();
  const solo = jest.fn().mockResolvedValue({});
  useOfflineQueueStore.setState({ items: queue() });
  const qc = new QueryClient();
  renderHook(() => useOfflineSubmit({ handlers: { gasto: { post: solo } }, autoSync: true }), {
    wrapper: ({ children }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>,
  });
  await settle();
  expect(solo).toHaveBeenCalledTimes(1);
  expect(useOfflineQueueStore.getState().items.map((i) => i.id)).toEqual(["a", "c"]);
});
