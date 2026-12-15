import { loadFont as loadInter } from "@remotion/google-fonts/Inter";
import { loadFont as loadOswald } from "@remotion/google-fonts/Oswald";
import { loadFont as loadMono } from "@remotion/google-fonts/ShareTechMono";
import { loadFont as loadStix } from "@remotion/google-fonts/STIXTwoText";

const INTER = loadInter("normal", { weights: ["400"], subsets: ["latin"] }).fontFamily;
const OSWALD = loadOswald("normal", { weights: ["700"], subsets: ["latin"] }).fontFamily;
const MONO = loadMono("normal", { weights: ["400"], subsets: ["latin"] }).fontFamily;
const SERIF = loadStix("normal", { weights: ["400"], subsets: ["latin"] }).fontFamily;

export const fonts = {
  inter: INTER,
  geist: OSWALD,
  mono: MONO,
  serif: SERIF,
  hand: SERIF,
} as const;
