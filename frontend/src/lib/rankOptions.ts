/** Ways to order Suggestions (Settings → Ranking, and the selector on the Suggestions page). */
export const RANK_OPTIONS: [string, string][] = [
  ["combined", "Combined score (racing + breeding, your mix)"],
  ["racing", "Racing score (how the bird raced)"],
  ["breeding", "Breeding score (offspring, siblings, parents)"],
  ["past_price", "Highest past price (earlier sales of the bird)"],
  ["scenario", "Race scenario (choose it on the Rankings screen)"],
  ["jacket_best", "Jacket place — best of Blue, Brown, Green"],
  ["jacket_blue", "Jacket place — Blue (Ace pigeon, all races)"],
  ["jacket_brown", "Jacket place — Brown (endurance, races 6–10)"],
  ["jacket_green", "Jacket place — Green (sprint, races 1–5)"],
];
