import { raffleDefaults, raffleSchema } from "@/features/fidelidad/schemas";

it("rechaza un año de cinco dígitos", () => {
  const result = raffleSchema.safeParse({
    ...raffleDefaults,
    date_from: "20261-01-01",
    date_to: "20261-01-31",
  });
  expect(result.error?.issues.map((i) => i.message)).toContain("Revisá el año");
});
