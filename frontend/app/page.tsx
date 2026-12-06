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
          <a className="nav-item disabled" href="#portfolio" aria-disabled="true"><WalletCards size={17} /> Portfolio <span className="nav-soon">Soon</span></a>
          <a className="nav-item disabled" href="#orders" aria-disabled="true"><ArrowDownWideNarrow size={17} /> Orders <span className="nav-soon">Soon</span></a>
        </nav>
        <div className="sidebar-bottom">
          <div className="simulation-note"><ShieldCheck size={17} /><span>Simulated environment</span><BadgeCheck size={14} /></div>
          <a className="help-link" href="https://github.com/pranavv1103/equitybridge/issues" target="_blank" rel="noreferrer"><CircleHelp size={16} /> Help &amp; feedback <ArrowUpRight size={13} /></a>
        </div>
      </aside>

      <section className="main-panel" id="market">
        <header className="topbar">
          <div className="breadcrumb"><span>Explore</span><span className="breadcrumb-slash">/</span><strong>Marketplace</strong></div>
          <div className="topbar-right"><span className="market-status"><i /> Market data updated today</span><button className="profile-button" aria-label="Investor profile">PT</button></div>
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
                  <button className="company-action" aria-label={`View ${company.name}`} title={`View ${company.name}`}><ArrowUpRight size={17} /></button>
                </article>
              ))}
            </div>
          )}

          <footer className="market-footnote"><ShieldCheck size={15} /><p>All companies, prices, valuations, and share availability shown are synthetic. Indicative prices are illustrative only and are not offers, quotes, or recommendations.</p></footer>
        </div>
      </section>
    </main>
  );
}