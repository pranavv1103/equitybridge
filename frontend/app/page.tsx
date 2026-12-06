"use client";

import { useEffect, useState } from "react";
import {
  ArrowDownWideNarrow,
  ArrowUpRight,
  BadgeCheck,
  Building2,
  ChevronDown,
  CircleHelp,
  Compass,
  Search,
  ShieldCheck,
  SlidersHorizontal,
  WalletCards,
  X,
} from "lucide-react";

type Company = {
  symbol: string;
  name: string;
  sector: string;
  description: string;
  headquarters: string;
  share_price_cents: number;
  valuation_usd: number;
  available_shares: number;
  price_change_bps: number;
  last_funding_round: string;
  founded_year: number;
};

type CompanyResponse = {
  items: Company[];
  total: number;
  limit: number;
  offset: number;
};

type InvestorProfile = {
  role: "investor" | "admin";
  kyc_status: string;
  accreditation_status: string;
};

type PortfolioPosition = {
  company_symbol: string;
  available_shares: number;
};

const apiBase = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
const formatPrice = (cents: number) =>
  new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(cents / 100);
const formatValuation = (amount: number) =>
  new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    notation: "compact",
    maximumFractionDigits: 1,
  }).format(amount);

export default function MarketplacePage() {
  const [companies, setCompanies] = useState<Company[]>([]);
  const [total, setTotal] = useState(0);
  const [search, setSearch] = useState("");
  const [sector, setSector] = useState("All sectors");
  const [sort, setSort] = useState("valuation_desc");
  const [loadState, setLoadState] = useState<"loading" | "ready" | "error">("loading");
  const [retry, setRetry] = useState(0);
  const [selectedCompany, setSelectedCompany] = useState<Company | null>(null);
  const [investor, setInvestor] = useState<InvestorProfile | null>(null);
  const [availableCash, setAvailableCash] = useState<number | null>(null);
  const [availableShares, setAvailableShares] = useState<number | null>(null);
  const [orderSide, setOrderSide] = useState<"buy" | "sell">("buy");
  const [orderQuantity, setOrderQuantity] = useState(1);
  const [limitPrice, setLimitPrice] = useState(0);
  const [orderBusy, setOrderBusy] = useState(false);
  const [orderMessage, setOrderMessage] = useState("");
  const [orderError, setOrderError] = useState("");
  const [orderKey, setOrderKey] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    const params = new URLSearchParams({ sort, limit: "24" });
    if (search.trim()) params.set("search", search.trim());
    if (sector !== "All sectors") params.set("sector", sector);

    fetch(`${apiBase}/api/companies?${params}`, { signal: controller.signal })
      .then((response) => {
        if (!response.ok) throw new Error(`Marketplace request failed (${response.status})`);
        return response.json() as Promise<CompanyResponse>;
      })
      .then((data) => {
        setCompanies(data.items);
        setTotal(data.total);
        setLoadState("ready");
      })
      .catch((error: unknown) => {
        if (error instanceof DOMException && error.name === "AbortError") return;
        setLoadState("error");
      });

    return () => controller.abort();
  }, [search, sector, sort, retry]);

  useEffect(() => {
    if (!selectedCompany) return;
    let active = true;
    fetch(`${apiBase}/api/auth/me`, { credentials: "include" })
      .then(async (response) => response.ok ? response.json() as Promise<InvestorProfile> : null)
      .then((profile) => { if (active) setInvestor(profile); })
      .catch(() => { if (active) setInvestor(null); });
    return () => { active = false; };
  }, [selectedCompany]);

  useEffect(() => {
    if (!selectedCompany || !investor) return;
    let active = true;
    Promise.all([
      fetch(`${apiBase}/api/portfolio/balance`, { credentials: "include" })
        .then((response) => response.ok ? response.json() as Promise<{ available_cents: number }> : null),
      fetch(`${apiBase}/api/portfolio/positions`, { credentials: "include" })
        .then((response) => response.ok ? response.json() as Promise<{ items: PortfolioPosition[] }> : null),
    ])
      .then(([balance, positions]) => {
        if (!active) return;
        if (balance) setAvailableCash(balance.available_cents);
        setAvailableShares(positions?.items.find((position) => position.company_symbol === selectedCompany.symbol)?.available_shares ?? 0);
      })
      .catch(() => { if (active) setAvailableCash(null); });
    return () => { active = false; };
  }, [selectedCompany, investor]);

  function openCompany(company: Company) {
    setSelectedCompany(company);
    setInvestor(null);
    setAvailableCash(null);
    setAvailableShares(null);
    setOrderSide("buy");
    setOrderMessage("");
    setOrderError("");
    setOrderQuantity(1);
    setLimitPrice(company.share_price_cents);
    setOrderKey(null);
  }

  async function submitOrder() {
    if (!selectedCompany) return;
    setOrderBusy(true);
    setOrderError("");
    setOrderMessage("");
    const requestKey = orderKey ?? globalThis.crypto.randomUUID();
    setOrderKey(requestKey);
    try {
      const response = await fetch(`${apiBase}/api/orders`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json", "Idempotency-Key": requestKey },
        body: JSON.stringify({
          symbol: selectedCompany.symbol,
          side: orderSide,
          limit_price_cents: limitPrice,
          quantity: orderQuantity,
        }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail ?? "Unable to place order.");
      setOrderMessage(result.status === "filled" ? "Your order filled." : `Your ${orderSide} limit order is open.`);
      setOrderKey(null);
      const balanceResponse = await fetch(`${apiBase}/api/portfolio/balance`, { credentials: "include" });
      if (balanceResponse.ok) setAvailableCash((await balanceResponse.json()).available_cents);
    } catch (error: unknown) {
      setOrderError(error instanceof Error ? error.message : "Unable to place order.");
    } finally {
      setOrderBusy(false);
    }
  }

  const sectors = [
    "All sectors",
    "Aerospace",
    "Advanced materials",
    "Biotechnology",
    "Climate technology",
    "Enterprise software",
    "Healthcare",
    "Industrial automation",
  ];

  return (
    <main className="app-shell">
      <aside className="sidebar">
        <a className="brand" href="#market" aria-label="EquityBridge home">
          <span className="brand-mark">E</span>
          <span>equity<span className="brand-light">bridge</span></span>
        </a>
        <div className="workspace-label">INVESTOR WORKSPACE</div>
        <nav className="primary-nav" aria-label="Primary navigation">
          <a className="nav-item active" href="#market"><Compass size={17} /> Marketplace</a>
          <a className="nav-item" href="/portfolio"><WalletCards size={17} /> Portfolio</a>
          <a className="nav-item" href="/portfolio#orders"><ArrowDownWideNarrow size={17} /> Orders</a>
        </nav>
        <div className="sidebar-bottom">
          <div className="simulation-note"><ShieldCheck size={17} /><span>Simulated environment</span><BadgeCheck size={14} /></div>
          <a className="help-link" href="https://github.com/pranavv1103/equitybridge/issues" target="_blank" rel="noreferrer"><CircleHelp size={16} /> Help &amp; feedback <ArrowUpRight size={13} /></a>
        </div>
      </aside>

      <section className="main-panel" id="market">
        <header className="topbar">
          <div className="breadcrumb"><span>Explore</span><span className="breadcrumb-slash">/</span><strong>Marketplace</strong></div>
          <div className="topbar-right"><span className="market-status"><i /> Synthetic sample data</span><a className="profile-link" href="/onboarding">Sign in</a></div>
        </header>

        <div className="page-content">
          <div className="intro-row">
            <div>
              <p className="eyebrow">PRIVATE COMPANY SECONDARIES</p>
              <h1>Find your next<br /><em>long-term</em> conviction.</h1>
              <p className="intro-copy">Explore a curated view of private companies and indicative share information.</p>
            </div>
            <div className="intro-stamp"><span className="stamp-number">08</span><span>synthetic<br />companies</span><Building2 size={17} /></div>
          </div>

          <div className="market-toolbar">
            <div className="search-box"><Search size={17} /><input aria-label="Search companies" placeholder="Search companies or ticker" value={search} onChange={(event) => { setSearch(event.target.value); setLoadState("loading"); }} /><kbd>⌘ K</kbd></div>
            <div className="toolbar-controls">
              <label className="select-wrap"><SlidersHorizontal size={15} /><select aria-label="Filter by sector" value={sector} onChange={(event) => { setSector(event.target.value); setLoadState("loading"); }}>{sectors.map((item) => <option key={item}>{item}</option>)}</select><ChevronDown size={14} /></label>
              <label className="select-wrap sort-select"><span className="sort-label">SORT</span><select aria-label="Sort companies" value={sort} onChange={(event) => { setSort(event.target.value); setLoadState("loading"); }}><option value="valuation_desc">Valuation</option><option value="name">Company name</option><option value="price_asc">Share price: low to high</option><option value="price_desc">Share price: high to low</option></select><ChevronDown size={14} /></label>
            </div>
          </div>

          <div className="results-heading"><div><span className="results-count">{loadState === "ready" ? total.toString().padStart(2, "0") : "--"}</span><span className="results-caption">companies</span></div><span className="indicative-label"><i /> INDICATIVE PRICES</span></div>

          {loadState === "loading" && <div className="state-panel" role="status">Loading marketplace listings...</div>}
          {loadState === "error" && <div className="state-panel error-panel" role="alert"><span>Marketplace data is unavailable.</span><button onClick={() => { setLoadState("loading"); setRetry((value) => value + 1); }}>Retry</button></div>}
          {loadState === "ready" && companies.length === 0 && <div className="state-panel">No companies match those filters. Try another search.</div>}

          {loadState === "ready" && companies.length > 0 && (
            <div className="company-grid">
              {companies.map((company, index) => (
                <article className="company-row" key={company.symbol} style={{ animationDelay: `${index * 45}ms` }}>
                  <div className="company-identity">
                    <div className={`company-monogram tone-${index % 5}`}>{company.symbol.slice(0, 2)}</div>
                    <div><h2>{company.name}</h2><p>{company.symbol}<span className="dot-separator">·</span>{company.headquarters}</p></div>
                  </div>
                  <div className="company-sector"><span>{company.sector}</span><small>{company.last_funding_round} <i>·</i> Founded {company.founded_year}</small></div>
                  <div className="company-metric"><span className="metric-label">INDICATIVE SHARE PRICE</span><strong>{formatPrice(company.share_price_cents)}</strong><small className={company.price_change_bps >= 0 ? "positive" : "negative"}>{company.price_change_bps >= 0 ? "+" : ""}{(company.price_change_bps / 100).toFixed(2)}% <span>vs. last round</span></small></div>
                  <div className="company-metric valuation"><span className="metric-label">INDICATIVE VALUATION</span><strong>{formatValuation(company.valuation_usd)}</strong><small>{company.available_shares.toLocaleString()} shares shown</small></div>
                  <button className="company-action" aria-label={`View ${company.name}`} title={`View ${company.name}`} onClick={() => openCompany(company)}><ArrowUpRight size={17} /></button>
                </article>
              ))}
            </div>
          )}

          <footer className="market-footnote"><ShieldCheck size={15} /><p>All companies, prices, valuations, and share availability shown are synthetic. Indicative prices are illustrative only and are not offers, quotes, or recommendations.</p></footer>
        </div>
      </section>

      {selectedCompany && (
        <div className="company-dialog-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) setSelectedCompany(null); }}>
          <section className="company-dialog" role="dialog" aria-modal="true" aria-labelledby="company-dialog-title">
            <header className="company-dialog-header">
              <div><p className="eyebrow">{selectedCompany.symbol} · {selectedCompany.sector.toUpperCase()}</p><h2 id="company-dialog-title">{selectedCompany.name}</h2></div>
              <button className="icon-button" onClick={() => setSelectedCompany(null)} aria-label="Close company details"><X size={17} /></button>
            </header>
            <p className="company-dialog-description">{selectedCompany.description}</p>
            <div className="company-dialog-facts">
              <div><span>HEADQUARTERS</span><strong>{selectedCompany.headquarters}</strong></div>
              <div><span>LAST FUNDING ROUND</span><strong>{selectedCompany.last_funding_round}</strong></div>
              <div><span>INDICATIVE VALUATION</span><strong>{formatValuation(selectedCompany.valuation_usd)}</strong></div>
              <div><span>INDICATIVE SHARE PRICE</span><strong>{formatPrice(selectedCompany.share_price_cents)}</strong></div>
            </div>
            <div className="order-ticket">
              <div className="order-ticket-heading"><div><h3>{orderSide === "buy" ? "Buy limit order" : "Sell limit order"}</h3><p>Simulated execution · Limit price only</p></div><span className={`ticket-side ${orderSide}`}>{orderSide.toUpperCase()}</span></div>
              {!investor ? (
                <div className="ticket-gate"><p>Sign in to place a simulated order.</p><a className="primary-action" href="/onboarding">Sign in</a></div>
              ) : investor.role !== "investor" || investor.kyc_status !== "approved" || investor.accreditation_status !== "approved" ? (
                <div className="ticket-gate"><p>Both simulated verification checks must be approved before trading.</p><a className="primary-action" href="/onboarding">View account</a></div>
              ) : (
                <>
                  <div className="order-side-segment" role="group" aria-label="Order side">
                    <button className={orderSide === "buy" ? "selected" : ""} onClick={() => { setOrderSide("buy"); setOrderKey(null); setOrderError(""); setOrderMessage(""); }} aria-pressed={orderSide === "buy"}>Buy</button>
                    <button className={orderSide === "sell" ? "selected" : ""} onClick={() => { setOrderSide("sell"); setOrderKey(null); setOrderError(""); setOrderMessage(""); }} aria-pressed={orderSide === "sell"}>Sell</button>
                  </div>
                  <div className="ticket-fields">
                    <label>Limit price <span>USD cents</span><input type="number" min="1" max="10000000000" step="1" value={limitPrice} onChange={(event) => { setLimitPrice(Number(event.target.value)); setOrderKey(null); }} /></label>
                    <label>Quantity <span>Shares</span><input type="number" min="1" max={orderSide === "sell" ? availableShares ?? 0 : 1000000} step="1" value={orderQuantity} onChange={(event) => { setOrderQuantity(Number(event.target.value)); setOrderKey(null); }} /></label>
                  </div>
                  <div className="ticket-estimate"><span>{orderSide === "buy" ? "Maximum cash reservation" : "Shares reserved"}</span><strong>{orderSide === "buy" ? formatPrice(limitPrice * orderQuantity) : orderQuantity.toLocaleString()}</strong></div>
                  {orderSide === "buy" && availableCash !== null && <p className="ticket-available">Available cash: {formatPrice(availableCash)}</p>}
                  {orderSide === "sell" && availableShares !== null && <p className="ticket-available">Available shares: {availableShares.toLocaleString()}</p>}
                  {orderError && <p className="form-message error-message" role="alert">{orderError}</p>}
                  {orderMessage && <p className="form-message success-message" role="status">{orderMessage} <a href="/portfolio">View portfolio</a></p>}
                  <button className="primary-action" onClick={submitOrder} disabled={orderBusy || limitPrice < 1 || orderQuantity < 1 || (orderSide === "sell" && (availableShares === null || orderQuantity > availableShares))}>{orderBusy ? "Submitting..." : `Place ${orderSide} order`}</button>
                </>
              )}
            </div>
            <p className="dialog-disclaimer">Synthetic company information and prices only. No real securities or funds.</p>
          </section>
        </div>
      )}
    </main>
  );
}