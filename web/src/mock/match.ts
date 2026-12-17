import assets from "./assets.json";
import type { Hero, Match } from "../model";

function named<T extends { name: string }>(rows: T[], name: string) {
  const found = rows.find((row) => row.name === name);
  if (!found) throw new Error("Missing fixture asset: " + name);
  return found;
}
export const heroes: Hero[] = assets.heroes;
export const initialRoster = [
  "Haze",
  "Abrams",
  "Infernus",
  "Ivy",
  "Dynamo",
  "Vindicta",
  "Seven",
  "Yamato",
  "Wraith",
  "Bebop",
  "Lash",
  "Kelvin",
].map((name) => named(heroes, name));
const item = (name: string) => named(assets.items, name);
const paths = [
  ["Rapid Rounds", "Bullet Lifesteal", "Tesla Bullets", "Ricochet"],
  ["Extra Health", "Melee Lifesteal", "Lifestrike", "Fortitude"],
  ["Extra Spirit", "Mystic Burst", "Spirit Lifesteal", "Spirit Burn"],
  ["Sprint Boots", "Healing Booster", "Rescue Beam", "Divine Barrier"],
  ["Extra Charge", "Mystic Expansion", "Improved Spirit", "Echo Shard"],
  ["Long Range", "Headshot Booster", "Sharpshooter", "Burst Fire"],
].map((names) => names.map(item));
const stats: [number, number, number, string][] = [
  [154, 14, 21840, "8/2/6"],
  [116, 7, 16420, "3/4/8"],
  [143, 12, 19200, "6/2/4"],
  [109, 9, 14700, "1/3/11"],
  [98, 6, 13200, "2/3/10"],
  [132, 11, 18500, "5/4/4"],
  [145, 9, 20340, "7/3/3"],
  [110, 4, 14600, "3/6/6"],
  [128, 7, 17680, "4/3/4"],
  [94, 6, 13400, "1/5/7"],
  [118, 8, 15900, "2/4/6"],
  [96, 7, 12700, "1/4/8"],
];
export function mockMatch(
  roster = initialRoster,
  you = 0,
  id: string | null = null,
): Match {
  return {
    id,
    roster,
    you,
    seconds: 1122,
    delay: 35,
    walkers: [3, 1],
    players: roster.map((hero, i) => {
      const [cs, denies, souls, kda] = stats[i];
      return {
        hero,
        cs,
        denies,
        souls,
        kda,
        items: paths[[0, 1, 2, 3, 4, 5, 2, 1, 0, 4, 5, 3][i]],
      };
    }),
    forecast: {
      series: [
        50, 47, 48, 52, 51, 55, 54, 50, 48, 53, 57, 56, 60, 59, 63, 61, 64,
      ],
      factors: [
        "Team soul advantage",
        "Two more walkers standing",
        "Enemy carry power spike",
      ],
    },
    threats: [
      {
        hero: roster[6],
        reason: "Burst damage can cut through your health.",
        spike: "Just bought Spirit Burn",
      },
      { hero: roster[8], reason: "Close-range fire punishes isolated fights." },
      { hero: roster[9], reason: "Crowd control can interrupt your escape." },
    ],
    purchases: [
      {
        kind: "Counter",
        item: item("Spirit Resilience"),
        reason: "Reduce incoming spirit damage",
        gain: 4.2,
      },
      {
        kind: "Next item",
        item: item("Knockdown"),
        reason: "Interrupt channeled abilities",
        gain: 2.8,
      },
    ],
    builds: [
      {
        id: 184026,
        name: "Sustained pressure",
        fit: 94,
        reason: "Stay in extended fights against burst damage.",
        order: "2 → 1 → 3 → 4",
        path: paths[0],
      },
      {
        id: 281643,
        name: "Mobile support",
        fit: 86,
        reason: "Reach isolated teammates and keep them alive.",
        order: "3 → 2 → 1 → 4",
        path: paths[3],
      },
    ],
  };
}
