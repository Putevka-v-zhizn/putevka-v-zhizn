const assert = require('node:assert/strict');
const test = require('node:test');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, 'static/nto_travel/profile_picker.js'), 'utf8');

// Minimal DOM doubles exercise the real event handlers without a browser or dependencies.
function setup(editable, selected = [], extraProfiles = []) {
    let focused;
    const focusCalls = [];
    class Element {
        constructor(tag) { this.tag = tag; this.children = []; this.events = {}; this.attributes = {}; this.value = ''; }
        append(...nodes) { this.children.push(...nodes); }
        replaceChildren(...nodes) { this.children = nodes; }
        setAttribute(key, value) { this.attributes[key] = value; }
        addEventListener(type, handler) { this.events[type] = handler; }
        focus(options) {
            focused = this;
            focusCalls.push({options, rowCount: ids['nto-profile-selected'].children.length});
        }
        click() { if (!this.disabled) this.events.click(); }
    }
    const profiles = [
        {id: '1', name: 'Анализ данных', city: 'Казань', active: true},
        {id: '2', name: 'Искусственный интеллект', city: 'Москва', active: true},
        {id: '3', name: 'Робототехника', city: 'Томск', active: false},
        ...extraProfiles,
    ];
    const ids = Object.fromEntries(['nto-profile-picker', 'nto-profile-data', 'nto-profile-search', 'nto-profile-results', 'nto-profile-selected', 'nto-trip-city', 'nto-profile-multiple-cities', 'nto-profile-announcement'].map(id => [id, new Element('div')]));
    ids['nto-profile-picker'].dataset = {editable: String(editable)};
    const hidden = new Element('input');
    ids['nto-profile-picker'].querySelector = () => hidden;
    ids['nto-profile-data'].textContent = JSON.stringify({profiles, selected, maxProfiles: 3});
    vm.runInNewContext(source, {document: {getElementById: id => ids[id], createElement: tag => new Element(tag)}});
    const list = ids['nto-profile-selected'];
    const results = ids['nto-profile-results'];
    const search = ids['nto-profile-search'];
    function find(nodes, label) {
        for (const node of nodes) {
            if (node.attributes['aria-label'] === label) return node;
            const child = find(node.children, label);
            if (child) return child;
        }
    }
    return {ids, hidden, list, results, search, focusCalls, focused: () => focused, click: label => {
        const button = find([...list.children, ...results.children], label);
        assert.ok(button, `Missing button: ${label}`);
        button.click();
    }};
}

test('search, add, reorder and remove keep priorities and destination in sync', () => {
    const ui = setup(true);
    ui.search.value = 'казань';
    ui.search.events.input();
    assert.equal(ui.results.children.length, 1);
    ui.click('Добавить: Анализ данных — Казань');
    assert.equal(ui.hidden.value, '["1"]');
    assert.equal(ui.ids['nto-trip-city'].textContent, 'Казань');
    ui.click('Добавить: Искусственный интеллект — Москва');
    assert.equal(ui.hidden.value, '["1","2"]');
    assert.equal(ui.ids['nto-profile-multiple-cities'].hidden, false);
    ui.click('Поднять: Искусственный интеллект');
    assert.equal(ui.hidden.value, '["2","1"]');
    assert.equal(ui.ids['nto-trip-city'].textContent, 'Москва');
    assert.equal(ui.list.children[0].children[0].textContent, 'Приоритет 1');
    assert.equal(ui.list.children[1].children[0].textContent, 'Приоритет 2');
    ui.click('Опустить: Искусственный интеллект');
    assert.equal(ui.hidden.value, '["1","2"]');
    ui.click('Удалить: Анализ данных');
    assert.equal(ui.hidden.value, '["2"]');
    assert.equal(ui.ids['nto-trip-city'].textContent, 'Москва');
    assert.equal(ui.focused(), ui.search);
    ui.click('Удалить: Искусственный интеллект');
    assert.equal(ui.hidden.value, '[]');
    assert.equal(ui.ids['nto-trip-city'].textContent, '—');
    assert.equal(ui.results.children.length, 2); // inactive profiles are never offered
    ui.search.value = 'нет такого профиля';
    ui.search.events.input();
    assert.equal(ui.results.children[0].textContent, 'Ничего не найдено.');
});

test('third choice locks search until a priority is freed', () => {
    const ui = setup(true, ['1', '2'], [
        {id: '4', name: 'А', city: 'Томск', active: true},
        {id: '5', name: 'Б', city: 'Москва', active: true},
    ]);
    const fourth = ui.results.children[1];
    ui.click('Добавить: А — Томск');
    assert.equal(ui.search.disabled, true);
    assert.match(ui.results.children[0].textContent, /Все три приоритета заняты/);
    fourth.click();
    assert.equal(ui.hidden.value, '["1","2","4"]');
    ui.click('Удалить: Анализ данных');
    assert.equal(ui.search.disabled, false);
    ui.click('Добавить: Б — Москва');
    assert.equal(ui.hidden.value, '["2","4","5"]');
    assert.equal(ui.search.disabled, true);
});

test('justification remains required and highlights only blank answers', () => {
    const ui = setup(true, ['1', '2']);
    for (const row of ui.list.children) {
        const [label, answer] = row.children.at(-1).children;
        const marker = label.children[0];
        assert.equal(marker.className, 'text-danger');
        assert.equal(marker.textContent.trim(), '*');
        assert.equal(marker.title, 'Обязательно для отправки');
        assert.equal(answer.attributes['aria-invalid'], 'true');
        for (const value of ['Ответ', '   ', '']) {
            answer.value = value;
            answer.events.input();
            assert.equal(answer.attributes['aria-invalid'], String(!value.trim()));
            assert.equal(answer.attributes['aria-required'], 'true');
        }
    }
});

test('answers stay with profiles while questions follow priorities', () => {
    const ui = setup(true, ['1', '2']);
    const field = index => ui.list.children[index].children.at(-1).children;
    const [label, answer] = field(0);
    assert.match(label.textContent, /первого приоритета/);
    assert.equal(label.htmlFor, answer.id);
    answer.value = 'Изучаю статистику';
    answer.events.input();
    ui.click('Опустить: Анализ данных');
    assert.match(field(1)[0].textContent, /второго приоритета/);
    assert.equal(field(1)[1].name, 'justification_1');
    assert.equal(field(1)[1].value, answer.value);
    assert.equal(field(0)[1].value, '');
    ui.click('Удалить: Искусственный интеллект');
    assert.equal(field(0)[1].value, answer.value);
    assert.match(field(0)[0].textContent, /первого приоритета/);
});

test('read-only picker preserves order and offers no editing controls', () => {
    const ui = setup(false, ['2', '1']);
    assert.equal(ui.hidden.value, '["2","1"]');
    assert.equal(ui.ids['nto-trip-city'].textContent, 'Москва');
    assert.equal(ui.list.children[0].children.length, 2);
    assert.equal(ui.results.children.length, 0);
});

test('reordering restores focus without scrolling after the whole list is rendered', () => {
    const ui = setup(true, ['1', '2', '3']);
    for (const label of ['Поднять: Искусственный интеллект', 'Опустить: Искусственный интеллект']) {
        ui.click(label);
        const call = ui.focusCalls.at(-1);
        assert.equal(call.options.preventScroll, true);
        assert.equal(call.rowCount, 3);
    }
    assert.equal(ui.focusCalls.length, 2);
});
