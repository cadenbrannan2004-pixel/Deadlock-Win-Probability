import { Button } from "@base-ui/react/button";
import { useId, useState } from "react";
import { Art, Inventory, cost } from "./art";
import type { Match } from "./model";

export function Scoreboard({
  players,
  you,
  seconds,
  walkers,
}: Pick<Match, "players" | "you" | "seconds" | "walkers">) {
  return (
    <section className="panel board">
      <div className="row">
        <h2>Scoreboard</h2>
        <p>
          Walkers standing · <b className="up">{walkers[0]}</b> /{" "}
          <b className="down">{walkers[1]}</b>
        </p>
      </div>
      <div className="scroll">
        {["Your team", "Enemy team"].map((team, t) => {
          const side = players.slice(t * 6, t * 6 + 6);
          return (
            <table
              key={team}
              className={t ? "enemy" : "friendly"}
              aria-label={team}
            >
              <thead>
                <tr>
                  <th>
                    {team} ·{" "}
                    {(side.reduce((sum, p) => sum + p.souls, 0) / 1000).toFixed(
                      1,
                    )}
                    k
                  </th>
                  <th>CS</th>
                  <th>CS/min</th>
                  <th>Denies</th>
                  <th>Lane Δ</th>
                  <th>K/D/A</th>
                  <th>Net worth</th>
                  <th>Items</th>
                </tr>
              </thead>
              <tbody>
                {side.map((p, i) => {
                  const delta = p.souls - players[(1 - t) * 6 + i].souls;
                  return (
                    <tr
                      key={p.hero.id}
                      className={you === t * 6 + i ? "selected" : ""}
                    >
                      <th scope="row">
                        <Art asset={p.hero} />
                        {p.hero.name}
                        {you === t * 6 + i && <em>YOU</em>}
                      </th>
                      <td>{p.cs}</td>
                      <td>
                        {(seconds > 0 ? (60 * p.cs) / seconds : 0).toFixed(1)}
                      </td>
                      <td>{p.denies}</td>
                      <td className={delta < 0 ? "down" : "up"}>
                        {delta.toLocaleString("en-US", {
                          signDisplay: "exceptZero",
                        })}
                      </td>
                      <td>{p.kda}</td>
                      <td>{p.souls.toLocaleString("en-US")}</td>
                      <td>
                        <Inventory items={p.items} />
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          );
        })}
      </div>
      <footer>
        Lane Δ compares souls with the opposing player in the same row.
      </footer>
    </section>
  );
}

export function Probability({ series, factors }: Match["forecast"]) {
  const gradientId = useId();
  const points = series
    .map((v, i) => (i * 300) / Math.max(1, series.length - 1) + "," + (100 - v))
    .join(" ");
  return (
    <section className="panel">
      <h2>Win probability</h2>
      <div className="trend">
        <strong>{series.at(-1)}%</strong>
        <svg
          viewBox="0 0 300 100"
          role="img"
          aria-label={
            "Win probability trend from " +
            series[0] +
            "% to " +
            series.at(-1) +
            "%"
          }
        >
          <defs>
            <linearGradient id={gradientId} x2="0%" y2="100%">
              <stop stopColor="currentColor" stopOpacity=".35" />
              <stop offset="1" stopColor="currentColor" stopOpacity="0" />
            </linearGradient>
          </defs>
          <path
            d="M0 50H300"
            stroke="currentColor"
            strokeDasharray="4 5"
            opacity=".5"
          />
          <polygon
            points={"0,100 " + points + " 300,100"}
            fill={`url(#${gradientId})`}
          />
          <polyline
            points={points}
            fill="none"
            stroke="currentColor"
            strokeWidth="3"
          />
        </svg>
      </div>
      <small>Top factors</small>
      <ul>
        {factors.map((f) => (
          <li key={f}>{f}</li>
        ))}
      </ul>
    </section>
  );
}

export function Threats({ threats }: Pick<Match, "threats">) {
  return (
    <section className="panel">
      <h2>Who Counters You</h2>
      {threats.map(({ hero, reason, spike }) => (
        <div key={hero.id} className="detail">
          <Art asset={hero} />
          <div>
            <b>{hero.name}</b>
            <p>{reason}</p>
            {spike && (
              <strong className="down" role="alert">
                Power spike · {spike}
              </strong>
            )}
          </div>
        </div>
      ))}
    </section>
  );
}

export function Purchases({ purchases }: Pick<Match, "purchases">) {
  return (
    <section className="panel">
      <h2>Item recommendations</h2>
      {purchases.map(({ item, kind, reason, gain }) => (
        <div className="detail" key={item.id}>
          <Art asset={item} />
          <div>
            <small>{kind}</small>
            <b>{item.name}</b>
            <p>
              {item.slot} · {cost(item)} souls
            </p>
            <p>{reason}</p>
          </div>
          <strong className="up">+{gain}% win</strong>
        </div>
      ))}
    </section>
  );
}

function Build({ build }: { build: Match["builds"][number] }) {
  const [label, setLabel] = useState("Copy");
  async function copy() {
    try {
      await navigator.clipboard.writeText(String(build.id));
      setLabel("Copied");
    } catch {
      setLabel("Select ID to copy manually");
    }
  }
  return (
    <article>
      <div className="row">
        <b>{build.name}</b>
        <strong className="up">{build.fit}% fit</strong>
      </div>
      <p>{build.reason}</p>
      <div className="row">
        <Inventory items={build.path} />
        <span>Abilities {build.order}</span>
      </div>
      <div className="row">
        <span>
          Build ID <code>{build.id}</code>
        </span>
        <Button
          aria-label={`Copy Build ID ${build.id}`}
          onClick={copy}
          aria-live="polite"
        >
          {label}
        </Button>
      </div>
    </article>
  );
}
export function Builds({ builds }: Pick<Match, "builds">) {
  return (
    <section className="panel builds">
      <h2>Community builds</h2>
      {builds.map((build) => (
        <Build key={build.id} build={build} />
      ))}
    </section>
  );
}
