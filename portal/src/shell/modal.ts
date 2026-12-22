import { useEffect, type RefObject } from "react";

/** Opens a dialog over the page for as long as it is there, and gives the focus back to what opened it. */
export function useModal(box: RefObject<HTMLDialogElement | null>) {
  useEffect(() => {
    const el = box.current!, was = document.activeElement as HTMLElement | null;
    el.showModal();
    return () => {
      el.close();
      was?.focus({ preventScroll: true });
    };
  }, [box]);
}
