import assert from 'node:assert/strict';
import test from 'node:test';
import {monthCells, formatDate} from '../../static/workforce/revenue-calendar.js';

test('calendar starts on Monday and includes six complete weeks', () => {
  const cells = monthCells(2026, 10);
  assert.equal(cells.length, 42);
  assert.equal(cells[0].getDay(), 1);
  assert.equal(cells[41].getDay(), 0);
  assert.equal(formatDate(cells[0]), '2026-10-26');
});

test('leap day appears once and month boundaries remain consecutive', () => {
  const cells = monthCells(2028, 1);
  assert.equal(cells.filter(date => formatDate(date) === '2028-02-29').length, 1);
  const index = cells.findIndex(date => formatDate(date) === '2028-02-29');
  assert.equal(formatDate(cells[index + 1]), '2028-03-01');
});

test('January calendar includes the previous December correctly', () => {
  const cells = monthCells(2026, 0);
  assert.equal(formatDate(cells[0]), '2025-12-29');
  assert.equal(formatDate(cells[3]), '2026-01-01');
});
