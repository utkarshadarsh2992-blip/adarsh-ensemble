export type DialogCloseRef = { current: () => void };
/** Install modal focus/keyboard behavior once for the dialog's mounted lifetime. */
export function installDialogBehavior(
  element: HTMLElement,
  closeRef: DialogCloseRef,
  doc: Document = document,
): () => void {
  const previous = doc.activeElement as HTMLElement | null;
  const focus = () =>
    element
      .querySelector<HTMLElement>("button,input,select,textarea")
      ?.focus();
  focus();
  const listener = (event: KeyboardEvent) => {
    if (event.key === "Escape") {
      closeRef.current();
      return;
    }
    if (event.key !== "Tab") return;
    const all = Array.from(
      element.querySelectorAll<HTMLElement>(
        'button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled),[tabindex="0"]',
      ),
    );
    const first = all[0];
    const last = all.at(-1);
    if (event.shiftKey && doc.activeElement === first) {
      event.preventDefault();
      last?.focus();
    } else if (!event.shiftKey && doc.activeElement === last) {
      event.preventDefault();
      first?.focus();
    }
  };
  const previousOverflow = doc.body.style.overflow;
  doc.addEventListener("keydown", listener);
  doc.body.style.overflow = "hidden";
  return () => {
    doc.removeEventListener("keydown", listener);
    doc.body.style.overflow = previousOverflow;
    previous?.focus();
  };
}
