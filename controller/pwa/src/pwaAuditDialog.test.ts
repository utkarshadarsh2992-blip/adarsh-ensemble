import { test } from "node:test";
import assert from "node:assert/strict";
import {
  installDialogBehavior,
  type DialogCloseRef,
} from "./dialogBehavior";
type FocusTarget = {
  focus: () => void;
  focusCount: number;
};
function fixture() {
  const doc = {
    activeElement: null as FocusTarget | null,
    body: { style: { overflow: "clip" } },
    listeners: new Map<string, EventListenerOrEventListenerObject>(),
    addEventListener(type: string, listener: EventListenerOrEventListenerObject) {
      this.listeners.set(type, listener);
    },
    removeEventListener(type: string) {
      this.listeners.delete(type);
    },
  };
  const target = (): FocusTarget => ({
    focusCount: 0,
    focus() {
      this.focusCount += 1;
      doc.activeElement = this;
    },
  });
  const trigger = target();
  const close = target();
  const input = target();
  const submit = target();
  doc.activeElement = trigger;
  const element = {
    querySelector: () => close,
    querySelectorAll: () => [close, input, submit],
  } as unknown as HTMLElement;
  return { doc, trigger, close, input, submit, element };
}
function dispatchKey(
  doc: ReturnType<typeof fixture>["doc"],
  key: string,
  shiftKey = false,
) {
  let prevented = false;
  const event = {
    key,
    shiftKey,
    preventDefault() {
      prevented = true;
    },
  } as KeyboardEvent;
  const listener = doc.listeners.get("keydown");
  assert.ok(listener);
  if (typeof listener === "function") listener(event);
  else listener.handleEvent(event);
  return prevented;
}
test("PWA audit: dialog behavior reads the latest close callback without reinstalling its listener", () => {
  const { doc, element, close } = fixture();
  let oldCalls = 0;
  let latestCalls = 0;
  const closeRef: DialogCloseRef = { current: () => oldCalls++ };
  const cleanup = installDialogBehavior(
    element,
    closeRef,
    doc as unknown as Document,
  );
  const installedListener = doc.listeners.get("keydown");
  assert.equal(doc.activeElement, close);
  assert.equal(doc.body.style.overflow, "hidden");
  // React updates the ref on rerender; the mount-scoped listener remains stable.
  closeRef.current = () => latestCalls++;
  assert.equal(doc.listeners.get("keydown"), installedListener);
  dispatchKey(doc, "Escape");
  assert.equal(oldCalls, 0);
  assert.equal(latestCalls, 1);
  cleanup();
});
test("PWA audit: modal tabbing wraps and unmount restores prior focus and page overflow", () => {
  const { doc, trigger, close, submit, element } = fixture();
  const closeRef: DialogCloseRef = { current: () => {} };
  const cleanup = installDialogBehavior(
    element,
    closeRef,
    doc as unknown as Document,
  );
  doc.activeElement = submit;
  assert.equal(dispatchKey(doc, "Tab"), true);
  assert.equal(doc.activeElement, close);
  doc.activeElement = close;
  assert.equal(dispatchKey(doc, "Tab", true), true);
  assert.equal(doc.activeElement, submit);
  cleanup();
  assert.equal(doc.activeElement, trigger);
  assert.equal(doc.body.style.overflow, "clip");
  assert.equal(doc.listeners.size, 0);
});
