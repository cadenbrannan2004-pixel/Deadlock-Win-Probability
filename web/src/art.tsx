import { Tooltip } from "@base-ui/react/tooltip";
import type { Hero, Item } from "./model";
export function Art({
  asset,
  portrait = false,
}: {
  asset: Hero | Item;
  portrait?: boolean;
}) {
  const src =
    "icon_url" in asset
      ? ((portrait ? asset.image_url : asset.icon_url) ??
        asset.image_url ??
        asset.icon_url)
      : asset.image_url;
  return (
    <img
      key={src}
      alt=""
      src={src || "/fallback.svg"}
      onError={(e) => {
        if (!e.currentTarget.src.endsWith("/fallback.svg"))
          e.currentTarget.src = "/fallback.svg";
      }}
    />
  );
}
export function cost(item: Item) {
  return item.tier === 5 && item.cost === 9999
    ? "—"
    : item.cost.toLocaleString("en-US");
}
export function Inventory({ items }: { items: Item[] }) {
  return (
    <div className="inventory">
      {items.map((item) => (
        <Tooltip.Root key={item.id}>
          <Tooltip.Trigger aria-label={item.name}>
            <Art asset={item} />
          </Tooltip.Trigger>
          <Tooltip.Portal>
            <Tooltip.Positioner sideOffset={6}>
              <Tooltip.Popup className="bubble">
                {item.name} · {item.slot} · {cost(item)} souls
              </Tooltip.Popup>
            </Tooltip.Positioner>
          </Tooltip.Portal>
        </Tooltip.Root>
      ))}
    </div>
  );
}
