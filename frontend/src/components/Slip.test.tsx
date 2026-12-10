import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { LeaveRequest } from "../lib/types";
import { checkText, Slip } from "./Slip";

const rahul: LeaveRequest = {
  id: 1, employee_id: 4, employee: "Rahul Sharma", job_title: "Senior Backend Engineer", leave_type_code: "CL",
  leave_type: "Casual Leave", max_consecutive_days: 3, start_date: "2026-12-21", end_date: "2026-12-29", days: 6,
  reason: "Family wedding", status: "pending", applied_at: "2026-12-08T10:00:00Z",
  balance: { allotted: 12, carried_forward: 0, used: 8, remaining: 4, pending: 6, available: -2 },
  checks: [
    { check: "balance", ok: false, detail: "" },
    { check: "max_consecutive_days", ok: false, detail: "" },
  ],
  team_overlap: [{ full_name: "Mohit Kamath", start_date: "2026-12-22", end_date: "2026-12-22", status: "approved" }],
};

describe("Slip", () => {
  it("explains failed checks in plain language from the request's own numbers", () => {
    expect(checkText(rahul.checks[0]!, rahul)).toBe("Only 4 days of casual leave free; asking for 6 days.");
    expect(checkText(rahul.checks[1]!, rahul)).toBe("Casual Leave allows at most 3 days in a row; asking for 6 days.");
  });
  it("shows the team overlap and a stamp once decided", () => {
    const { container, getByText } = render(<Slip req={rahul} stamp={{ label: "Rejected", tone: "reject" }} />);
    expect(getByText(/Also away/).textContent).toBe("Also away: Mohit Kamath (Tue, 22 Dec).");
    expect(container.querySelector(".stamp")?.textContent).toBe("Rejected");
    expect(container.querySelectorAll(".slip-checks li.bad")).toHaveLength(2);
  });
});
