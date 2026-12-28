import { Drawer as Base } from "@base-ui/react/drawer";
import { X } from "lucide-react";
import type { ReactNode } from "react";
import { Button } from "@portal/ui/button";
import { Drawer, DrawerClose, DrawerContent, DrawerHeader, DrawerTitle } from "@portal/ui/drawer";
import type { Sheet } from "./over";
import { p } from "./words/common";

/** One thing by itself on a phone, from below and over the page, where the thumb is. It is pulled down, closed, or left by pressing beside it or by the way back, which is all the same (./over.ts). */
export function Below({ id, title, sheet: { open, held, close }, children }: { /** Its name in the address. */ id: string; title: ReactNode; sheet: Sheet; children: ReactNode }) {
  return (
    // Refused, it is told so: else it begins to go, and Android's own way back asks it no more.
    <Drawer showSwipeHandle open={open === id} onOpenChange={(to, asked) => { if (to) return; if (held) asked.cancel(); else close(); }}>
      {/* A phone's keyboard lies over what is at the foot of a page, so what is typed in is brought above it. */}
      <Base.VirtualKeyboardProvider>
        <DrawerContent className="cp-below">
          <DrawerHeader><DrawerTitle>{title}</DrawerTitle><DrawerClose render={<Button variant="ghost" size="icon-sm" />} aria-label={p("bar.close")} disabled={held}><X className="i" aria-hidden="true" /></DrawerClose></DrawerHeader>
          <div className="cp-below-is">{children}</div>
        </DrawerContent>
      </Base.VirtualKeyboardProvider>
    </Drawer>
  );
}
