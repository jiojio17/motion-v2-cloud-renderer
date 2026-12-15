import type React from "react";
import { FILM_DURATION_FRAMES, GeneratedFilm } from "./GeneratedFilm";

export type Film = {
  id: string;
  component: React.FC;
  durationInFrames?: number;
  width?: number;
  height?: number;
};

export const FILMS: Film[] = [
  {
    id: "kairo-anim-film",
    component: GeneratedFilm,
    durationInFrames: FILM_DURATION_FRAMES,
    width: 1080,
    height: 1920,
  },
];
