"use client";

import { useEffect, useState, type FormEvent } from "react";
import Link from "next/link";
import { ArrowLeft, Check, CircleAlert, LogOut, ShieldCheck, X } from "lucide-react";

type Investor = {
  id: string;
  email: string;
  role: "investor" | "admin";
  kyc_status: string;
  accreditation_status: string;
  created_at: string;
};

type AuthResponse = {
  investor: Investor;
};

type SettlementJob = {
  trade_id: string;
  state: "pending" | "retry" | "settled" | "dead_letter";
  attempt_count: number;
  next_attempt_at: string;
  last_error: string | null;
};

type ReconciliationReport = {
  pending_cash_cents: number;
  clearing_cash_cents: number;
  share_discrepancies: { investor_id: string; company_symbol: string; expected_reserved_shares: number; actual_reserved_shares: number }[];
  balanced: boolean;
};

const apiBase = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${apiBase}${path}`, {
    ...init,
    credentials: "include",
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(body?.detail ?? "The request could not be completed.");
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

function VerificationStatus({ label, status }: { label: string; status: string }) {
  return (
    <div className="verification-item">
      <span className="verification-label">{label}</span>
      <span className={`verification-value status-${status}`}><i />{status.replace("_", " ")}</span>
    </div>
  );
}

export default function OnboardingPage() {
  const [investor, setInvestor] = useState<Investor | null>(null);
  const [investors, setInvestors] = useState<Investor[]>([]);
  const [settlementJobs, setSettlementJobs] = useState<SettlementJob[]>([]);
  const [reconciliation, setReconciliation] = useState<ReconciliationReport | null>(null);
  const [adminRefresh, setAdminRefresh] = useState(0);
  const [mode, setMode] = useState<"login" | "register">("register");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [checkingSession, setCheckingSession] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    let active = true;
    request<Investor>("/api/auth/me")
      .then((profile) => { if (active) setInvestor(profile); })
      .catch((requestError: unknown) => {
        if (active && requestError instanceof Error && !requestError.message.includes("Authentication required")) {
          setError(requestError.message);
        }
      })
      .finally(() => { if (active) setCheckingSession(false); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (investor?.role !== "admin") return;
    let active = true;
    Promise.all([
      request<{ items: Investor[] }>("/api/admin/investors"),
      request<{ items: SettlementJob[] }>("/api/admin/settlements"),
      request<ReconciliationReport>("/api/admin/reconciliation"),
    ])
      .then(([investorResponse, jobResponse, report]) => {
        if (!active) return;
        setInvestors(investorResponse.items);
        setSettlementJobs(jobResponse.items);
        setReconciliation(report);
      })
      .catch((requestError: unknown) => {
        if (active && requestError instanceof Error) setError(requestError.message);
      });
    return () => { active = false; };
  }, [investor?.id, investor?.role, adminRefresh]);

  async function submitCredentials(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const response = await request<AuthResponse>(`/api/auth/${mode}`, {
        method: "POST",
        body: JSON.stringify({ email, password }),
      });
      setInvestor(response.investor);
      setPassword("");
      setNotice(mode === "register" ? "Your simulated investor account is ready." : "You are signed in.");
    } catch (requestError: unknown) {
      setError(requestError instanceof Error ? requestError.message : "Unable to sign in.");
    } finally {
      setBusy(false);
    }
  }

  async function submitVerification() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const updated = await request<Investor>("/api/auth/verification", { method: "POST" });
      setInvestor(updated);
      setNotice("Your simulated verification request is in the review queue.");
    } catch (requestError: unknown) {
      setError(requestError instanceof Error ? requestError.message : "Unable to submit verification.");
    } finally {
      setBusy(false);
    }
  }

  async function reviewInvestor(target: Investor, decision: "approved" | "rejected") {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const updated = await request<Investor>(`/api/admin/investors/${target.id}/review`, {
        method: "POST",
        body: JSON.stringify({ kyc_status: decision, accreditation_status: decision }),
      });
      setInvestors((current) => current.map((item) => item.id === updated.id ? updated : item));
      setNotice(`Verification ${decision} for ${updated.email}.`);
    } catch (requestError: unknown) {
      setError(requestError instanceof Error ? requestError.message : "Unable to review verification.");
    } finally {
      setBusy(false);
    }
  }

  async function processSettlements() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await request<{ items: SettlementJob[] }>("/api/admin/settlements/process", { method: "POST" });
      setNotice(`Processed ${result.items.length} settlement job${result.items.length === 1 ? "" : "s"}.`);
      setAdminRefresh((value) => value + 1);
    } catch (requestError: unknown) {
      setError(requestError instanceof Error ? requestError.message : "Unable to process settlements.");
    } finally {
      setBusy(false);
    }
  }

  async function retrySettlement(tradeId: string) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await request<SettlementJob>(`/api/admin/settlements/${tradeId}/retry`, { method: "POST" });
      setNotice("Settlement job returned to the retry queue.");
      setAdminRefresh((value) => value + 1);
    } catch (requestError: unknown) {
      setError(requestError instanceof Error ? requestError.message : "Unable to retry settlement.");
    } finally {
      setBusy(false);
    }
  }

  async function signOut() {
    setBusy(true);
    try {
      await request<void>("/api/auth/logout", { method: "POST" });
      setInvestor(null);
      setInvestors([]);
      setSettlementJobs([]);
      setReconciliation(null);
      setNotice("You are signed out.");
    } catch (requestError: unknown) {
      setError(requestError instanceof Error ? requestError.message : "Unable to sign out.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="onboarding-page">
      <header className="onboarding-topbar">
        <Link className="brand" href="/" aria-label="EquityBridge home">
          <span className="brand-mark">E</span><span>equity<span className="brand-light">bridge</span></span>
        </Link>
        <Link className="back-link" href="/"><ArrowLeft size={15} /> Marketplace</Link>
      </header>

      <div className="onboarding-layout">
        <section className="onboarding-intro">
          <p className="eyebrow">INVESTOR ACCESS</p>
          <h1>Private markets,<br /><em>thoughtfully</em> explored.</h1>
          <p className="onboarding-copy">A simulated account to explore the marketplace and its verification workflow.</p>
          <div className="access-principle"><ShieldCheck size={18} /><span>Verification is simulated.<br />No identity documents are collected.</span></div>
          <div className="onboarding-index"><span>01</span><i /><span>02</span><i /><span>03</span></div>
        </section>

        <section className="onboarding-panel" aria-live="polite">
          {checkingSession ? <div className="onboarding-loading">Checking your session...</div> : investor ? (
            <div className="account-view">
              <div className="account-heading">
                <div><p className="eyebrow">{investor.role === "admin" ? "OPERATIONS ACCESS" : "INVESTOR ACCOUNT"}</p><h2>{investor.role === "admin" ? "Review workspace" : "Your account"}</h2></div>
                <button className="icon-button" onClick={signOut} disabled={busy} aria-label="Sign out" title="Sign out"><LogOut size={17} /></button>
              </div>
              <div className="account-email">{investor.email}<span>{investor.role}</span></div>

              {investor.role === "admin" ? (
                <div className="review-workspace">
                  <div className="section-heading"><div><h3>Verification queue</h3><p>Simulated status review</p></div><span className="queue-count">{investors.filter((item) => item.kyc_status === "under_review").length.toString().padStart(2, "0")}</span></div>
                  {investors.filter((item) => item.role !== "admin").map((item) => (
                    <article className="review-row" key={item.id}>
                      <div className="review-person"><strong>{item.email}</strong><span>Added {new Date(`${item.created_at}Z`).toLocaleDateString()}</span></div>
                      <div className="review-status"><span>KYC: {item.kyc_status.replace("_", " ")}</span><span>Accreditation: {item.accreditation_status.replace("_", " ")}</span></div>
                      {item.kyc_status === "under_review" && item.accreditation_status === "under_review" ? (
                        <div className="review-actions">
                          <button className="review-button approve" disabled={busy} onClick={() => reviewInvestor(item, "approved")} aria-label={`Approve ${item.email}`}><Check size={15} /> Approve</button>
                          <button className="review-button reject" disabled={busy} onClick={() => reviewInvestor(item, "rejected")} aria-label={`Reject ${item.email}`}><X size={15} /> Reject</button>
                        </div>
                      ) : <span className="review-complete">No action</span>}
                    </article>
                  ))}
                  {investors.filter((item) => item.role !== "admin").length === 0 && <p className="empty-queue">No investor accounts yet.</p>}
                  <div className="settlement-operations">
                    <div className="section-heading"><div><h3>Settlement operations</h3><p>Durable simulated trade processing</p></div><span className={`reconciliation-state ${reconciliation?.balanced ? "balanced" : "attention"}`}><i />{reconciliation?.balanced ? "Balanced" : "Review"}</span></div>
                    <div className="reconciliation-strip">
                      <div><span>Pending cash</span><strong>{new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format((reconciliation?.pending_cash_cents ?? 0) / 100)}</strong></div>
                      <div><span>Clearing cash</span><strong>{new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format((reconciliation?.clearing_cash_cents ?? 0) / 100)}</strong></div>
                      <div><span>Share discrepancies</span><strong>{reconciliation?.share_discrepancies.length ?? "--"}</strong></div>
                    </div>
                    <button className="process-settlements" onClick={processSettlements} disabled={busy}>Process due settlements</button>
                    {settlementJobs.filter((job) => job.state !== "settled").map((job) => (
                      <article className="settlement-row" key={job.trade_id}>
                        <div><strong>{job.trade_id.slice(0, 12)}</strong><span>Next attempt {new Date(job.next_attempt_at).toLocaleString()}</span></div>
                        <span className={`settlement-state ${job.state}`}>{job.state.replace("_", " ")}</span>
                        <span className="settlement-attempts">{job.attempt_count} attempts</span>
                        {job.state === "dead_letter" && <button className="review-button reject" disabled={busy} onClick={() => retrySettlement(job.trade_id)}>Retry</button>}
                        {job.last_error && <small className="settlement-error">{job.last_error}</small>}
                      </article>
                    ))}
                    {settlementJobs.every((job) => job.state === "settled") && <p className="empty-queue">No pending settlement jobs.</p>}
                  </div>
                </div>
              ) : (
                <>
                  <div className="verification-grid">
                    <VerificationStatus label="Identity check" status={investor.kyc_status} />
                    <VerificationStatus label="Accreditation" status={investor.accreditation_status} />
                  </div>
                  <div className="verification-note"><ShieldCheck size={17} /><p>This demo records verification states only. It does not collect documents or establish real-world eligibility.</p></div>
                  <button className="primary-action" onClick={submitVerification} disabled={busy || investor.kyc_status === "under_review" || investor.kyc_status === "approved"}>
                    {investor.kyc_status === "under_review" ? "In review" : investor.kyc_status === "approved" ? "Verification approved" : "Request simulated verification"}
                  </button>
                </>
              )}
            </div>
          ) : (
            <div className="auth-view">
              <p className="eyebrow">WELCOME TO EQUITYBRIDGE</p>
              <h2>{mode === "register" ? "Create an account" : "Welcome back"}</h2>
              <p className="form-intro">{mode === "register" ? "Start with a simulated investor profile." : "Sign in to your simulated investor workspace."}</p>
              <div className="auth-segment" role="tablist" aria-label="Account action">
                <button role="tab" aria-selected={mode === "register"} className={mode === "register" ? "selected" : ""} onClick={() => { setMode("register"); setError(""); }}>Create account</button>
                <button role="tab" aria-selected={mode === "login"} className={mode === "login" ? "selected" : ""} onClick={() => { setMode("login"); setError(""); }}>Sign in</button>
              </div>
              <form className="auth-form" onSubmit={submitCredentials}>
                <label htmlFor="account-email">Email address</label>
                <input id="account-email" type="email" autoComplete="email" required maxLength={320} value={email} onChange={(event) => setEmail(event.target.value)} />
                <label htmlFor="account-password">Password</label>
                <input id="account-password" type="password" autoComplete={mode === "register" ? "new-password" : "current-password"} required minLength={mode === "register" ? 12 : 1} maxLength={256} value={password} onChange={(event) => setPassword(event.target.value)} />
                {mode === "register" && <p className="password-hint">Use at least 12 characters.</p>}
                <button className="primary-action" type="submit" disabled={busy}>{busy ? "Please wait..." : mode === "register" ? "Create simulated account" : "Sign in"}</button>
              </form>
            </div>
          )}
          {error && <p className="form-message error-message" role="alert"><CircleAlert size={15} />{error}</p>}
          {notice && <p className="form-message success-message" role="status"><Check size={15} />{notice}</p>}
        </section>
      </div>
      <footer className="onboarding-footer"><span>EquityBridge demo</span><span>Simulated funds · No real securities</span></footer>
    </main>
  );
}