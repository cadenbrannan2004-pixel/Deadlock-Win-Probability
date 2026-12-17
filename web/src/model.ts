export interface Hero {
  id: number;
  name: string;
  icon_url: string | null;
  image_url: string | null;
}
export interface Item {
  id: number;
  name: string;
  slot: string;
  cost: number;
  tier: number;
  image_url: string | null;
}
export interface Player {
  hero: Hero;
  cs: number;
  denies: number;
  souls: number;
  kda: string;
  items: Item[];
}
export interface Match {
  id: string | null;
  roster: Hero[];
  you: number;
  seconds: number;
  delay: number;
  players: Player[];
  walkers: [number, number];
  forecast: { series: number[]; factors: string[] };
  threats: { hero: Hero; reason: string; spike?: string }[];
  purchases: { item: Item; kind: string; reason: string; gain: number }[];
  builds: {
    id: number;
    name: string;
    fit: number;
    reason: string;
    order: string;
    path: Item[];
  }[];
}
