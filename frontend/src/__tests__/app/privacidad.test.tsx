import { render, screen } from "@testing-library/react";

import PrivacidadPage from "@/app/privacidad/page";

describe("Política de privacidad", () => {
  it("dice cómo pedir el borrado de los datos y cómo cortar los avisos", () => {
    render(<PrivacidadPage />);

    expect(
      screen.getByRole("heading", { level: 1, name: "Política de privacidad" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "Cómo pedir que borren tus datos" }),
    ).toBeInTheDocument();
    expect(screen.getByText(/respondé BAJA/i)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "privacidad@carwashdetailapp.com" })).toHaveAttribute(
      "href",
      "mailto:privacidad@carwashdetailapp.com",
    );
  });
});
