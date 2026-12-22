import { truncateToWidth, type Component } from "@earendil-works/pi-tui";
import { RAIL } from "./layout.ts";
import { dim } from "./style.ts";

// a picture in the chat is shown by its name, under the message
export interface ImageRef { name: string; }

export class ImageBlock implements Component {
  private img: ImageRef;

  constructor(img: ImageRef) {
    this.img = img;
  }

  render(width: number): string[] {
    return [truncateToWidth(dim(` ${RAIL.line}  ▧ ${this.img.name}`), width)];
  }

  invalidate() {}
}
