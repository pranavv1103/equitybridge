"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { ArrowLeft, ArrowUpRight, CircleAlert, X } from "lucide-react";

type Position = {
  company_symbol: string;
  company_name: string;
  total_shares: number;
  reserved_shares: number;
  available_shares: number;
};

type Order = {
  order_id: string;
  company_symbol: string;
  side: "buy" | "sell";
  limit_price_cents: number;
  quantity: number;
  remaining_quantity: number;
  status: string;
  created_at: string;
  expires_at: string;
};

type PortfolioData = {
  balance_cents: number;
  available_cents: number;
  positions: Position[];
  orders: Order[];
};

const apiBase = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
const currency = (cents: number) =>
  new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(cents / 100);

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${apiBase}${path}`, {
    ...init,
    credentials: "include",
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(body?.detail ?? "Portfolio data is unavailable.");
  }
  return response.json() as Promise<T>;
}

export default function PortfolioPage() {
  const [data, setData] = useState<PortfolioData | null>(null);
  const [loading, setLoading] = useState(true);
  const [signedOut, setSignedOut] = useState(false);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    let active = true;
    Promise.all([
      request<{ balance_cents: number; available_cents: number }>("/api/portfolio/balance"),
      request<{ items: Position[] }>("/api/portfolio/positions"),
      request<{ items: Order[] }>("/api/orders"),
    ])
      .then(([balance, positions, orders]) => {
        if (active) setData({ ...balance, positions: positions.items, orders: orders.items });
      })
      .catch((requestError: unknown) => {
        if (!active) return;
        const message = requestError instanceof Error ? requestError.message : "Unable to load portfolio.";
        if (message.includes("Authentication required") || message.includes("Invalid or expired")) {
          setSignedOut(true);
        } else {
          setError(message);
        }
      })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [refresh]);

  async function cancelOrder(orderId: string) {
    setError("");
    try {
      await request<Order>(`/api/orders/${orderId}`, { method: "DELETE" });
      setRefresh((value) => value + 1);
    } catch (requestError: unknown) {
      setError(requestError instanceof Error ? requestError.message : "Unable to cancel order.");
    }
  }

  const activeOrders = data?.orders.filter((order) => ["open", "partially_filled"].includes(order.status)) ?? [];

  return (
    <main className="portfolio-page">
      <header className="portfolio-topbar">
        <Link className="brand" href="/" aria-label="EquityBridge home"><span className="brand-mark">E</span><span>equity<span className="brand-light">bridge</span></span></Link>
        <Link className="back-link" href="/"><ArrowLeft size={15} /> Marketplace</Link>
      </header>
      <div className="portfolio-content">
        <div className="portfolio-heading">
          <div><p className="eyebrow">INVESTOR WORKSPACE</p><h1>Your portfolio</h1><p className="portfolio-subtitle">Simulated balances, holdings, and open orders.</p></div>
          <Link className="portfolio-market-link" href="/">Explore marketplace <ArrowUpRight size={14} /></Link>
        </div>

        {loading && <div className="state-panel" role="status">Loading portfolio...</div>}
        {signedOut && <div className="portfolio-auth-state"><p>Sign in to view your account activity.</p><Link className="primary-action" href="/onboarding">Sign in</Link></div>}
        {error && <p className="form-message error-message" role="alert"><CircleAlert size={15} />{error}</p>}
        {!loading && data && (
          <>
            <section className="balance-band" aria-label="Account balances">
              <div><span className="balance-label">TOTAL SIMULATED CASH</span><strong>{currency(data.balance_cents)}</strong></div>
              <div><span className="balance-label">AVAILABLE TO TRADE</span><strong>{currency(data.available_cents)}</strong></div>
              <div><span className="balance-label">POSITIONS</span><strong>{data.positions.length.toString().padStart(2, "0")}</strong></div>
              <div><span className="balance-label">OPEN ORDERS</span><strong>{activeOrders.length.toString().padStart(2, "0")}</strong></div>
            </section>

            <section className="portfolio-section" id="orders">
              <div className="portfolio-section-heading"><div><h2>Share positions</h2><p>Simulated ownership</p></div></div>
              {data.positions.length === 0 ? <p className="portfolio-empty">No share positions yet.</p> : (
                <div className="portfolio-table-wrap"><table className="portfolio-table"><thead><tr><th>Company</th><th>Total shares</th><th>Reserved</th><th>Available</th></tr></thead><tbody>
                  {data.positions.map((position) => <tr key={position.company_symbol}><td><strong>{position.company_name}</strong><span>{position.company_symbol}</span></td><td>{position.total_shares.toLocaleString()}</td><td>{position.reserved_shares.toLocaleString()}</td><td>{position.available_shares.toLocaleString()}</td></tr>)}
                </tbody></table></div>
              )}
            </section>

            <section className="portfolio-section">
              <div className="portfolio-section-heading"><div><h2>Orders</h2><p>Limit orders and execution status</p></div></div>
              {data.orders.length === 0 ? <p className="portfolio-empty">No orders yet. <Link href="/">Browse companies <ArrowUpRight size={12} /></Link></p> : (
                <div className="portfolio-table-wrap"><table className="portfolio-table"><thead><tr><th>Company</th><th>Side</th><th>Limit price</th><th>Quantity</th><th>Remaining</th><th>Status</th><th /></tr></thead><tbody>
                  {data.orders.map((order) => <tr key={order.order_id}><td><strong>{order.company_symbol}</strong><span>{new Date(order.created_at).toLocaleDateString()}</span></td><td className={`order-side ${order.side}`}>{order.side}</td><td>{currency(order.limit_price_cents)}</td><td>{order.quantity.toLocaleString()}</td><td>{order.remaining_quantity.toLocaleString()}</td><td><span className={`order-status ${order.status}`}>{order.status.replace("_", " ")}</span></td><td>{["open", "partially_filled"].includes(order.status) && <button className="icon-button cancel-order" onClick={() => cancelOrder(order.order_id)} aria-label={`Cancel ${order.side} order for ${order.company_symbol}`} title="Cancel order"><X size={15} /></button>}</td></tr>)}
                </tbody></table></div>
              )}
            </section>
          </>
        )}
      </div>
      <footer className="onboarding-footer"><span>EquityBridge demo</span><span>Simulated balances · No real funds</span></footer>
    </main>
  );
}