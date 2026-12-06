const DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];

const LABELS = {
  en: {
    title: "Weekly heating programme", cube: "Cube", room: "Room", load: "Read from Cube",
    save: "Save changes", remove: "Remove", add: "Add period", temperature: "Temperature (°C)",
    until: "Until", copy: "Copy here", copyFrom: "Copy from", none: "No MAX! Cube is available.",
    rooms: "This Cube has no rooms with thermostats.", unreadable: "No programme was read for this room.",
    discard: "Discard your unsaved changes?", select: "Choose a day",
    differences: "Stored programmes differ in this room", source: "Programme read from",
    unify: "Apply this day to the room", unreported: "Programme unavailable",
    pending: "Awaiting readback", confirmed: "Verified", sent_not_confirmed: "Not verified",
    rejected: "Cube rejected the write", delivery_unknown: "Delivery unknown", not_sent: "Not sent",
    interval: "At least ten minutes are needed to split the last period.",
    days: ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
  },
  cs: {
    title: "Týdenní program vytápění", cube: "Cube", room: "Místnost", load: "Načíst z Cube",
    save: "Uložit změny", remove: "Odebrat", add: "Přidat úsek", temperature: "Teplota (°C)",
    until: "Do", copy: "Zkopírovat sem", copyFrom: "Kopírovat z", none: "Žádné Cube není dostupné.",
    rooms: "Toto Cube nemá místnosti s termostaty.", unreadable: "Program této místnosti se nepodařilo načíst.",
    discard: "Zahodit neuložené změny?", select: "Vyber den",
    differences: "Uložené programy v místnosti se liší", source: "Program načtený z",
    unify: "Použít tento den v celé místnosti", unreported: "Program nedostupný",
    pending: "Čeká na zpětné čtení", confirmed: "Ověřeno", sent_not_confirmed: "Neověřeno",
    rejected: "Cube zápis odmítlo", delivery_unknown: "Doručení neznámé", not_sent: "Neodesláno",
    interval: "K rozdělení posledního úseku je potřeba alespoň deset minut.",
    days: ["Pondělí", "Úterý", "Středa", "Čtvrtek", "Pátek", "Sobota", "Neděle"],
  },
};

const STYLES = `
  :host { display: block; color: var(--primary-text-color); }
  header { display: flex; align-items: center; gap: 12px; min-height: 56px;
    padding: 0 16px; background: var(--app-header-background-color);
    color: var(--app-header-text-color); font-size: 20px; font-weight: 500; }
  main { max-width: 1440px; margin: auto; padding: 16px; }
  .toolbar, .actions { display: flex; flex-wrap: wrap; align-items: end; gap: 8px; }
  .toolbar { margin-bottom: 12px; }
  label { display: grid; gap: 4px; font-size: 13px; }
  input, select, button { box-sizing: border-box; min-height: 36px; border-radius: 6px;
    border: 1px solid var(--divider-color); padding: 5px 8px; font: inherit;
    color: var(--primary-text-color); background: var(--card-background-color); }
  button { cursor: pointer; }
  button:disabled { cursor: default; opacity: .48; }
  .primary { color: var(--text-primary-color); background: var(--primary-color); }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 250px), 1fr));
    gap: 12px; margin-top: 16px; }
  section { padding: 12px; border: 1px solid var(--divider-color); border-radius: 12px;
    background: var(--card-background-color); }
  h2 { font-size: 17px; margin: 0 0 8px; }
  p, ul { margin: 6px 0; }
  .period { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) auto;
    align-items: end; gap: 6px; margin-bottom: 8px; }
  .period input { width: 100%; }
  .subtle { color: var(--secondary-text-color); font-size: 14px; }
  .notice { color: var(--warning-color, var(--secondary-text-color)); }
  .actions { margin-top: 10px; }
`;

function node(tag, text) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  return element;
}

function label(text, control) {
  const element = node("label", text);
  element.append(control);
  return element;
}

function select(options, value, onChange) {
  const element = node("select");
  for (const [id, name] of options) {
    element.append(new Option(name, id));
  }
  element.value = value;
  element.onchange = () => onChange(element.value);
  return element;
}

class MaxcubeRoomProgramme extends HTMLElement {
  #hass;
  #cubes = [];
  #entryId = "";
  #rooms = [];
  #room;
  #draft = {};
  #dirty = new Set();
  #copyFrom = "";
  #results = {};
  #message = "";
  #busy = false;
  #saveButton;

  constructor() {
    super();
    this.attachShadow({ mode: "open" });
  }

  set hass(value) {
    const first = !this.#hass;
    this.#hass = value;
    if (first) this.#run(() => this.#loadCubes());
  }

  set narrow(value) {
    const menu = this.shadowRoot.querySelector("ha-menu-button");
    if (menu) menu.narrow = value;
    this._narrow = value;
  }

  get #labels() {
    return this.#hass.language === "cs" ? LABELS.cs : LABELS.en;
  }

  #call(type, data) {
    return this.#hass.callWS({ type: `maxcube/${type}`, ...data });
  }

  async #run(operation) {
    if (this.#busy) return;
    this.#busy = true;
    this.#message = "";
    this.#render();
    try {
      await operation();
    } catch (error) {
      this.#message = error.message || String(error);
    } finally {
      this.#busy = false;
      this.#render();
    }
  }

  async #loadCubes() {
    this.#cubes = await this.#call("cubes");
    const cube = this.#cubes.find(({ id }) => id === this.#entryId) || this.#cubes[0];
    if (cube) {
      await this.#loadRooms(cube.id);
    } else {
      this.#entryId = "";
      this.#rooms = [];
      this.#chooseRoom(undefined);
    }
  }

  async #loadRooms(entryId) {
    if (this.#entryId !== entryId) {
      this.#entryId = entryId;
      this.#rooms = [];
      this.#chooseRoom(undefined);
      this.#render();
    }
    const rooms = await this.#call("read_rooms", { entry_id: entryId });
    const selected = rooms.find((room) => room.id === this.#room?.id);
    this.#rooms = rooms;
    this.#chooseRoom(selected || rooms[0]);
  }

  #chooseRoom(room) {
    this.#room = room;
    this.#draft = structuredClone(room?.programme || {});
    this.#dirty.clear();
    this.#results = {};
    this.#copyFrom = "";
  }

  #canDiscard() {
    return !this.#dirty.size || window.confirm(this.#labels.discard);
  }

  #edit(day) {
    this.#dirty.add(day);
    this.#saveButton.disabled = this.#busy;
  }

  async #save() {
    const days = DAYS.filter((day) => this.#dirty.has(day));
    const changes = Object.fromEntries(days.map((day) => [day, this.#draft[day]]));
    const expected = Object.fromEntries(days.map((day) => [day, this.#room.programme[day]]));
    this.#results = await this.#call("save_programme", {
      entry_id: this.#entryId, room_id: this.#room.id, changes, expected,
      members: this.#room.devices.map((device) => device.serial),
    });
    for (const day of days) {
      if (["pending", "confirmed"].includes(this.#results[day])) this.#dirty.delete(day);
    }
  }

  #button(text, onClick, disabled = false) {
    const button = node("button", text);
    button.type = "button";
    button.disabled = this.#busy || disabled;
    button.onclick = onClick;
    return button;
  }

  #field(value, name, onInput, type = "text") {
    const input = node("input");
    input.type = type;
    input.value = value;
    input.disabled = this.#busy || !onInput;
    if (onInput) input.oninput = () => onInput(input.value);
    return [label(name, input), input];
  }

  #addPeriod(day) {
    const points = this.#draft[day];
    const [hour, minute] = (points.at(-2)?.until || "00:00").split(":").map(Number);
    const start = hour * 60 + minute;
    const split = Math.floor((start + 1440) / 10) * 5;
    if (!Number.isFinite(split) || split <= start || split >= 1440) {
      this.#message = this.#labels.interval;
    } else {
      const until = [Math.floor(split / 60), split % 60].map((n) => String(n).padStart(2, "0")).join(":");
      points.splice(-1, 0, { temp: points.at(-1).temp, until });
      this.#edit(day);
    }
    this.#render();
  }

  #dayCard(day, text) {
    const labels = this.#labels;
    const points = this.#draft[day];
    const card = node("section");
    card.append(node("h2", text));
    for (const [index, point] of points.entries()) {
      const row = node("div");
      row.className = "period";
      const update = (key, value) => {
        point[key] = value;
        this.#edit(day);
      };
      const [temperature, input] = this.#field(point.temp, labels.temperature,
        (value) => update("temp", value), "number");
      input.min = 4.5;
      input.max = 30.5;
      input.step = 0.5;
      const last = index === points.length - 1;
      const [until, time] = this.#field(point.until, labels.until,
        last ? null : (value) => update("until", value));
      time.placeholder = "HH:MM";
      const remove = this.#button("×", () => {
        points.splice(index, 1);
        points.at(-1).until = "24:00";
        this.#edit(day);
        this.#render();
      }, points.length === 1);
      remove.setAttribute("aria-label", labels.remove);
      row.append(temperature, until, remove);
      card.append(row);
    }
    const actions = node("div");
    actions.className = "actions";
    actions.append(this.#button(labels.add, () => this.#addPeriod(day), points.length >= 13));
    if (this.#copyFrom && this.#copyFrom !== day) {
      actions.append(this.#button(labels.copy, () => {
        this.#draft[day] = structuredClone(this.#draft[this.#copyFrom]);
        this.#edit(day);
        this.#render();
      }));
    }
    if (this.#room.devices.some((device) => device.different_days.includes(day))) {
      actions.append(this.#button(labels.unify, () => this.#edit(day)));
    }
    card.append(actions);
    if (this.#results[day]) card.append(node("p", labels[this.#results[day]]));
    return card;
  }

  #render() {
    const labels = this.#labels;
    const style = node("style", STYLES);
    const header = node("header");
    const menu = node("ha-menu-button");
    menu.hass = this.#hass;
    menu.narrow = this._narrow;
    header.append(menu, node("span", labels.title));
    const main = node("main");
    const toolbar = node("div");
    toolbar.className = "toolbar";
    if (this.#cubes.length) {
      const cubes = select(this.#cubes.map(({ id, name }) => [id, name]), this.#entryId, (id) => {
        if (this.#canDiscard()) this.#run(() => this.#loadRooms(id));
        else this.#render();
      });
      cubes.disabled = this.#busy || this.#cubes.length === 1;
      toolbar.append(label(labels.cube, cubes));
    }
    if (this.#rooms.length) {
      const rooms = select(this.#rooms.map(({ id, name }) => [String(id), name]),
        String(this.#room.id), (id) => {
          if (this.#canDiscard()) this.#chooseRoom(this.#rooms.find((room) => String(room.id) === id));
          this.#render();
        });
      rooms.disabled = this.#busy;
      toolbar.append(label(labels.room, rooms));
    }
    toolbar.append(this.#button(labels.load, () => {
      if (this.#canDiscard()) this.#run(() => this.#loadCubes());
    }));
    main.append(toolbar);
    if (this.#message) {
      const message = node("p", this.#message);
      message.className = "notice";
      message.setAttribute("role", "alert");
      main.append(message);
    }
    if (!this.#busy && !this.#message && !this.#room) {
      main.append(node("p", this.#cubes.length ? labels.rooms : labels.none));
    }
    if (this.#room && !this.#room.source) main.append(node("p", labels.unreadable));
    if (this.#room?.source) {
      const list = node("ul");
      list.className = "subtle";
      for (const device of this.#room.devices) {
        const status = Object.entries(device.status).map(([day, value]) =>
          `${labels.days[DAYS.indexOf(day)]} – ${labels[value]}`);
        if (device.serial === this.#room.source) status.unshift(labels.source);
        if (!device.reported) status.push(labels.unreported);
        if (device.different_days.length) status.push(labels.differences);
        list.append(node("li", [device.name, ...status].join(" · ")));
      }
      const copyFrom = select([["", labels.select], ...DAYS.map((day, index) => [day, labels.days[index]])],
        this.#copyFrom, (day) => { this.#copyFrom = day; this.#render(); });
      copyFrom.disabled = this.#busy;
      this.#saveButton = this.#button(labels.save, () => this.#run(() => this.#save()), !this.#dirty.size);
      this.#saveButton.className = "primary";
      toolbar.append(label(labels.copyFrom, copyFrom), this.#saveButton);
      const grid = node("div");
      grid.className = "grid";
      for (const [index, day] of DAYS.entries()) {
        if (this.#draft[day]?.length) grid.append(this.#dayCard(day, labels.days[index]));
      }
      main.append(list, grid);
    }
    this.shadowRoot.replaceChildren(style, header, main);
  }
}

customElements.define("maxcube-room-programme", MaxcubeRoomProgramme);
