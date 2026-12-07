import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({
  usePathname: () => "/",
  useRouter: () => ({ push: vi.fn() }),
}));
vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...props}>
      {children}
    </a>
  ),
}));

import Home from "@/components/home";

function accountResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function installAccountFetch(respond: () => Promise<Response>) {
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    const url = String(input);
    if (url.endsWith("/api/account")) {
      return respond();
    }
    return new Promise<Response>(() => undefined);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

beforeEach(() => {
  localStorage.clear();
  document.documentElement.className = "";
  document.documentElement.lang = "en";
  document.documentElement.setAttribute("dir", "ltr");
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("home account boundary", () => {
  it("test_account_loading_state_is_explicit_and_admin_is_hidden", () => {
    installAccountFetch(() => new Promise<Response>(() => undefined));
    render(<Home locale="en" />);

    expect(screen.getByTestId("account-role")).toHaveTextContent("Role loading");
    expect(screen.getByText("Loading the local account")).toBeInTheDocument();
    expect(screen.getByText("1 of 6")).toBeInTheDocument();
    expect(screen.queryByText("Administration")).not.toBeInTheDocument();
  });

  it("test_owner_account_presents_administrator_and_seven_destinations", async () => {
    installAccountFetch(async () => accountResponse({ role: "owner" }));
    render(<Home locale="en" />);

    await waitFor(() =>
      expect(screen.getByTestId("account-role")).toHaveTextContent("Owner · Administrator"),
    );
    expect(screen.getByText("1 of 7")).toBeInTheDocument();
    expect(screen.getAllByText("Administration").length).toBeGreaterThan(0);
  });

  it("test_member_account_cannot_see_administration", async () => {
    installAccountFetch(async () => accountResponse({ role: "member" }));
    render(<Home locale="en" />);

    await waitFor(() => expect(screen.getByTestId("account-role")).toHaveTextContent("Member"));
    expect(screen.getByText("1 of 6")).toBeInTheDocument();
    expect(screen.queryByText("Administration")).not.toBeInTheDocument();
  });

  it("test_http_500_maps_to_an_unavailable_role", async () => {
    installAccountFetch(async () => accountResponse({ detail: "boom" }, 500));
    render(<Home locale="en" />);

    await waitFor(() =>
      expect(screen.getByTestId("account-role")).toHaveTextContent("Role unavailable"),
    );
    expect(screen.getByText("Account role unavailable")).toBeInTheDocument();
    expect(screen.getByText("1 of 6")).toBeInTheDocument();
    expect(screen.queryByText("Administration")).not.toBeInTheDocument();
  });

  it("test_missing_role_maps_to_unavailable", async () => {
    installAccountFetch(async () => accountResponse({ id: "user-1" }));
    render(<Home locale="en" />);

    await waitFor(() =>
      expect(screen.getByTestId("account-role")).toHaveTextContent("Role unavailable"),
    );
    expect(screen.getByText("Account role unavailable")).toBeInTheDocument();
  });

  it("test_unknown_role_maps_to_unavailable", async () => {
    installAccountFetch(async () => accountResponse({ role: "superuser" }));
    render(<Home locale="en" />);

    await waitFor(() =>
      expect(screen.getByTestId("account-role")).toHaveTextContent("Role unavailable"),
    );
    expect(screen.getByText("Account role unavailable")).toBeInTheDocument();
    expect(screen.queryByText("Administration")).not.toBeInTheDocument();
  });

  it("test_account_timeout_maps_to_unavailable", async () => {
    installAccountFetch(async () => {
      throw new DOMException("timed out", "TimeoutError");
    });
    render(<Home locale="en" />);

    await waitFor(() =>
      expect(screen.getByTestId("account-role")).toHaveTextContent("Role unavailable"),
    );
    expect(screen.getByText("Account role unavailable")).toBeInTheDocument();
  });
});

describe("localized home", () => {
  it("test_russian_home_content_is_present_before_account_data", () => {
    installAccountFetch(() => new Promise<Response>(() => undefined));
    render(<Home locale="ru" />);

    expect(screen.getByRole("heading", { level: 1, name: "Сегодня" })).toBeInTheDocument();
    expect(screen.getByText("1 из 6")).toBeInTheDocument();
    expect(screen.getByText("5 разделов пока не готовы")).toBeInTheDocument();
    expect(screen.getByText("Загружается локальная учётная запись")).toBeInTheDocument();
    expect(
      screen.getByRole("navigation", { name: "Основная навигация" }),
    ).toBeInTheDocument();
    expect(screen.getAllByText("Недоступно в этой сборке").length).toBeGreaterThan(0);
    expect(document.documentElement.dir).toBe("ltr");
  });

  it("test_hebrew_home_uses_rtl_and_hebrew_counts", () => {
    installAccountFetch(() => new Promise<Response>(() => undefined));
    render(<Home locale="he" />);

    expect(screen.getByRole("heading", { level: 1, name: "היום" })).toBeInTheDocument();
    expect(screen.getByText("1 מתוך 6")).toBeInTheDocument();
    expect(screen.getByText("5 יעדים עדיין לא מוכנים")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 2, name: "טרם נבנו" })).toBeInTheDocument();
    expect(screen.getByText(/מוצגים כמושבתים/)).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "ניווט ראשי" })).toBeInTheDocument();
    expect(document.documentElement.dir).toBe("rtl");
    expect(document.documentElement.lang).toBe("he");
  });
});
