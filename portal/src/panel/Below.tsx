import { Drawer as Base } from "@base-ui/react/drawer";
import { X } from "lucide-react";
import type { ReactNode } from "react";
import { Button } from "@portal/ui/button";
import { Drawer, DrawerClose, DrawerContent, DrawerHeader, DrawerTitle } from "@portal/ui/drawer";
import { p } from "./words";

/** One thing by itself on a phone, from below and over the page, where the thumb is. It is pulled down, closed, or left by pressing beside it. `held`: something is on its way and has to be answered here first. */
export function Below({ title, open, held = false, onOpen, children }: { title: ReactNode; open: boolean; held?: boolean; onOpen: (open: boolean) => void; children: ReactNode }) {
  return (
    <Drawer showSwipeHandle open={open} onOpenChange={(to) => { if (to || !held) onOpen(to); }}>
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
