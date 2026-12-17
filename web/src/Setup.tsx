import { Button } from "@base-ui/react/button";
import { Dialog } from "@base-ui/react/dialog";
import { Input } from "@base-ui/react/input";
import { Select } from "@base-ui/react/select";
import { Tabs } from "@base-ui/react/tabs";
import { useState } from "react";
import { Art } from "./art";
import type { Hero } from "./model";

interface Props {
  heroes: Hero[];
  roster: Hero[];
  you: number;
  matchId: string | null;
  onStart: (roster: Hero[], you: number, id: string | null) => void;
}

function HeroPicker({
  hero,
  choices,
  own,
  onPick,
}: {
  hero: Hero;
  choices: Hero[];
  own: boolean;
  onPick: (h: Hero) => void;
}) {
  return (
    <Dialog.Root>
      <Dialog.Trigger
        className={"portrait" + (own ? " own" : "")}
        aria-label={"Change " + hero.name}
      >
        <Art asset={hero} portrait />
        {own && <span className="you">YOU</span>}
        <span className="caption">
          {hero.name}
          <span aria-hidden>⇄</span>
        </span>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Backdrop className="shade" />
        <Dialog.Popup className="picker panel">
          <div className="row">
            <Dialog.Title>Replace {hero.name}</Dialog.Title>
            <Dialog.Close aria-label="Close">×</Dialog.Close>
          </div>
          <Dialog.Description>Choose an unassigned hero.</Dialog.Description>
          <div className="choices">
            {choices.map((h) => (
              <Dialog.Close key={h.id} onClick={() => onPick(h)}>
                <Art asset={h} />
                {h.name}
              </Dialog.Close>
            ))}
          </div>
        </Dialog.Popup>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

export function Setup({ heroes, roster, you, matchId, onStart }: Props) {
  const [picks, setPicks] = useState(roster);
  const [mine, setMine] = useState(you);
  const choices = heroes.filter((h) => !picks.some((p) => p.id === h.id));
  return (
    <main className="setup">
      <Tabs.Root defaultValue={matchId ? "live" : "instant"}>
        <div className="row heading">
          <div>
            <small>Live companion</small>
            <h1>Match setup</h1>
          </div>
          <Tabs.List aria-label="Match mode">
            <Tabs.Tab value="instant">Instant Matchup</Tabs.Tab>
            <Tabs.Tab value="live">Live match</Tabs.Tab>
          </Tabs.List>
        </div>
        <Tabs.Panel value="instant">
          {["Your team", "Enemy team"].map((title, t) => (
            <section key={title} className={t ? "enemy" : "friendly"}>
              <h2 className="team">
                {title}
                <span>6 / 6</span>
              </h2>
              <div className="cards">
                {picks.slice(t * 6, t * 6 + 6).map((h, j) => {
                  const index = t * 6 + j;
                  return (
                    <HeroPicker
                      key={index}
                      hero={h}
                      choices={choices}
                      own={index === mine}
                      onPick={(next) =>
                        setPicks(picks.map((p, i) => (i === index ? next : p)))
                      }
                    />
                  );
                })}
              </div>
            </section>
          ))}
          <div className="row actions">
            <Select.Root
              items={picks
                .slice(0, 6)
                .map((p, i) => ({ value: i, label: p.name }))}
              value={mine}
              onValueChange={(v) => {
                if (v !== null) setMine(v);
              }}
            >
              <Select.Label>Your hero</Select.Label>
              <Select.Trigger>
                <Art asset={picks[mine]} />
                <Select.Value />
                <Select.Icon>⌄</Select.Icon>
              </Select.Trigger>
              <Select.Portal>
                <Select.Positioner sideOffset={6} alignItemWithTrigger={false}>
                  <Select.Popup className="panel menu">
                    <Select.List>
                      {picks.slice(0, 6).map((h, i) => (
                        <Select.Item key={h.id} value={i}>
                          <Select.ItemText>{h.name}</Select.ItemText>
                          <Select.ItemIndicator>✓</Select.ItemIndicator>
                        </Select.Item>
                      ))}
                    </Select.List>
                  </Select.Popup>
                </Select.Positioner>
              </Select.Portal>
            </Select.Root>
            <Button
              className="primary"
              onClick={() => onStart(picks, mine, null)}
            >
              View matchup <span aria-hidden="true">→</span>
            </Button>
          </div>
        </Tabs.Panel>
        <Tabs.Panel value="live">
          <form
            className="panel finder"
            onSubmit={(e) => {
              e.preventDefault();
              onStart(
                picks,
                mine,
                String(new FormData(e.currentTarget).get("match")),
              );
            }}
          >
            <h2>Find a live match</h2>
            <p>
              Preview the simulated broadcast with your roster. Any positive
              match ID works.
            </p>
            <label>
              Match ID
              <Input
                name="match"
                defaultValue={matchId ?? ""}
                placeholder="155778804"
                inputMode="numeric"
                pattern="[1-9][0-9]*"
                required
              />
            </label>
            <Button className="primary" type="submit">
              Load match <span aria-hidden="true">→</span>
            </Button>
          </form>
        </Tabs.Panel>
      </Tabs.Root>
    </main>
  );
}
