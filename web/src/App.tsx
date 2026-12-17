import { useState } from "react";
import { Button } from "@base-ui/react/button";
import { Popover } from "@base-ui/react/popover";
import { Tooltip } from "@base-ui/react/tooltip";
import { Setup } from "./Setup";
import { Builds, Probability, Purchases, Scoreboard, Threats } from "./Panels";
import { heroes, initialRoster, mockMatch } from "./mock/match";
import type { Match } from "./model";

function Dashboard({ match, onBack }: { match: Match; onBack: () => void }) {
  const { seconds, id } = match;
  return (
    <main>
      <div className="row heading">
        <div>
          <small>
            {id ? "Match #" + id : "Instant Matchup"} ·{" "}
            {match.roster[match.you].name}
          </small>
          <h1>Match overview</h1>
        </div>
        <div className="clock">
          {Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, "0")}{" "}
          <span>~{match.delay} s behind</span>
        </div>
        <Button onClick={onBack}>← Match setup</Button>
      </div>
      <div className="dashboard">
        <Scoreboard {...match} />
        <aside>
          <Probability {...match.forecast} />
          <Threats threats={match.threats} />
        </aside>
        <Purchases purchases={match.purchases} />
        <Builds builds={match.builds} />
      </div>
    </main>
  );
}
export default function App() {
  const [match, setMatch] = useState<Match>();
  const [editing, setEditing] = useState(true);
  return (
    <Tooltip.Provider>
      <header>
        <div className="row mast">
          <div className="brand">
            <svg
              aria-hidden="true"
              width="42"
              height="42"
              viewBox="0 0 48 48"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
            >
              <path d="M24 2 43 24 24 46 5 24Z M1 24Q24 -1 47 24Q24 49 1 24Z" />
              <circle cx="24" cy="24" r="9" />
              <path fill="currentColor" d="M24 17 27 24 24 31 21 24Z" />
            </svg>
            SoulLedger
          </div>
          <Popover.Root>
            <Popover.Trigger className="demo">
              Demo data <span aria-hidden="true">ⓘ</span>
            </Popover.Trigger>
            <Popover.Portal>
              <Popover.Positioner sideOffset={10}>
                <Popover.Popup className="panel info">
                  <Popover.Title>Preview mode</Popover.Title>
                  <Popover.Description>
                    Hero and item art comes from the Deadlock API. Match stats,
                    forecasts and build IDs are examples. No live match is
                    connected.
                  </Popover.Description>
                </Popover.Popup>
              </Popover.Positioner>
            </Popover.Portal>
          </Popover.Root>
        </div>
      </header>
      {editing || !match ? (
        <Setup
          heroes={heroes}
          roster={match?.roster ?? initialRoster}
          you={match?.you ?? 0}
          matchId={match?.id ?? null}
          onStart={(p, y, id) => {
            setMatch(mockMatch(p, y, id));
            setEditing(false);
          }}
        />
      ) : (
        <Dashboard match={match} onBack={() => setEditing(true)} />
      )}
    </Tooltip.Provider>
  );
}
