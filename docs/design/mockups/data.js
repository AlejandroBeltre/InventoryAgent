/* Fake data for the mockups. Invented businesses and products; no real people. Product and supplier names are user data, so they are not translated. */
window.DATA = {
  suppliers: [
    { id: 1, name: 'Distribuidora Caribe SRL' }, { id: 2, name: 'Molinos del Cibao' },
    { id: 3, name: 'L\u00E1cteos del Yaque' }, { id: 4, name: 'Importadora Santo Domingo' }
  ],
  items: [
    { id: 1, sku: 'ARR-001', name: 'Arroz selecto 5 lb', uom: 'bolsa', pack: 10, active: true, tier: 2 },
    { id: 2, sku: 'ARR-002', name: 'Arroz selecto 25 lb', uom: 'saco', pack: 1, active: true, tier: 1 },
    { id: 3, sku: 'ACE-010', name: 'Aceite de soya 1 L', uom: 'botella', pack: 12, active: true, tier: 2, stale: true, lastData: '2026-10-02', demotedFrom: 3 },
    { id: 4, sku: 'LEC-020', name: 'Leche entera 1 L', uom: 'caja', pack: 12, active: true, tier: 1 },
    { id: 5, sku: 'HAB-031', name: 'Habichuelas rojas 1 lb', uom: 'bolsa', pack: 24, active: true, tier: 0 },
    { id: 6, sku: 'AZU-040', name: 'Az\u00FAcar crema 5 lb', uom: 'bolsa', pack: 10, active: true, tier: 2 },
    { id: 7, sku: 'CAF-050', name: 'Caf\u00E9 molido 454 g', uom: 'paquete', pack: 20, active: true, tier: 3 },
    { id: 8, sku: 'SAL-060', name: 'Sal yodada 1 kg', uom: 'bolsa', pack: 20, active: true, tier: 1 },
    { id: 9, sku: 'HAR-070', name: 'Harina de trigo 2 lb', uom: 'bolsa', pack: 20, active: true, tier: 1, stale: true, lastData: '2026-09-28', demotedFrom: 2 },
    { id: 10, sku: 'ATU-090', name: 'At\u00FAn en aceite 140 g', uom: 'lata', pack: 48, active: true, tier: 0 },
    { id: 11, sku: 'PAS-100', name: 'Espagueti 400 g', uom: 'paquete', pack: 24, active: true, tier: 2 },
    { id: 12, sku: 'JAB-110', name: 'Jab\u00F3n de cuaba 200 g', uom: 'barra', pack: 36, active: false, tier: 1 },
    { id: 13, sku: 'TOM-120', name: 'Salsa de tomate 8 oz', uom: 'lata', pack: 24, active: true, tier: 1 },
    { id: 14, sku: 'AGU-130', name: 'Agua 5 galones', uom: 'botell\u00F3n', pack: 1, active: true, tier: 3 }
  ],
  parts: [
    { id: 1, itemId: 1, supplierId: 2, moq: 20, pack: 10, lead: 7, cost: 245.5 },
    { id: 2, itemId: 1, supplierId: 1, moq: 50, pack: 10, lead: 4, cost: 252 },
    { id: 3, itemId: 4, supplierId: 3, moq: 24, pack: 12, lead: 3, cost: 68.25 },
    { id: 4, itemId: 6, supplierId: 1, moq: 30, pack: 10, lead: 5, cost: 198 }
  ],
  purchases: [
    { id: 1, itemId: 1, supplierId: 2, ordered: '2026-11-03', received: '2026-11-10', qty: 200, cost: 245.5 },
    { id: 2, itemId: 4, supplierId: 3, ordered: '2026-11-05', received: '2026-11-08', qty: 120, cost: 68.25 },
    { id: 3, itemId: 6, supplierId: 1, ordered: '2026-11-12', received: '2026-11-17', qty: 150, cost: 198 },
    { id: 4, itemId: 3, supplierId: 4, ordered: '2026-11-14', received: '2026-11-25', qty: 96, cost: 142.9 },
    { id: 5, itemId: 7, supplierId: 2, ordered: '2026-11-18', received: '2026-11-24', qty: 100, cost: 310 },
    { id: 6, itemId: 11, supplierId: 1, ordered: '2026-11-20', received: '2026-11-27', qty: 240, cost: 54.75 },
    { id: 7, itemId: 8, supplierId: 4, ordered: '2026-12-01', received: '2026-12-06', qty: 200, cost: 22.1 },
    { id: 8, itemId: 1, supplierId: 2, ordered: '2026-12-04', received: '2026-12-11', qty: 300, cost: 246 },
    { id: 9, itemId: 14, supplierId: 4, ordered: '2026-12-08', received: '2026-12-12', qty: 60, cost: 118 },
    { id: 10, itemId: 4, supplierId: 3, ordered: '2026-12-12', received: null, qty: 180, cost: 68.9 },
    { id: 11, itemId: 13, supplierId: 1, ordered: '2026-12-15', received: null, qty: 144, cost: 41.5 },
    { id: 12, itemId: 6, supplierId: 1, ordered: '2026-12-17', received: null, qty: 90, cost: 199.5 }
  ],
  counts: [
    { id: 1, itemId: 1, date: '2026-12-18', onHand: 140, source: 'count', stockout: false },
    { id: 2, itemId: 2, date: '2026-12-18', onHand: 12, source: 'count', stockout: false },
    { id: 3, itemId: 3, date: '2026-10-02', onHand: 30, source: 'count', stockout: false },
    { id: 4, itemId: 4, date: '2026-12-18', onHand: 0, source: 'count', stockout: true },
    { id: 5, itemId: 6, date: '2026-12-18', onHand: 85, source: 'system', stockout: false },
    { id: 6, itemId: 7, date: '2026-12-17', onHand: 44, source: 'count', stockout: false },
    { id: 7, itemId: 8, date: '2026-12-17', onHand: 310, source: 'count', stockout: false },
    { id: 8, itemId: 9, date: '2026-09-28', onHand: 18, source: 'count', stockout: false },
    { id: 9, itemId: 11, date: '2026-12-16', onHand: 96, source: 'count', stockout: false },
    { id: 10, itemId: 14, date: '2026-12-15', onHand: 22, source: 'count', stockout: false }
  ],
  adjustments: [
    { id: 1, itemId: 1, date: '2026-12-10', delta: -6, reason: 'damage', note: 'Bolsas rotas en almac\u00E9n' },
    { id: 2, itemId: 4, date: '2026-12-12', delta: -24, reason: 'loss', note: 'Cadena de fr\u00EDo interrumpida' },
    { id: 3, itemId: 8, date: '2026-12-14', delta: 10, reason: 'found', note: '' },
    { id: 4, itemId: 6, date: '2026-12-15', delta: -2, reason: 'correction', note: 'Error de conteo' },
    { id: 5, itemId: 14, date: '2026-12-16', delta: 4, reason: 'other', note: 'Devoluci\u00F3n de cliente' },
    { id: 6, itemId: 7, date: '2026-12-17', delta: -1, reason: 'damage', note: '' }
  ],
  stockouts: [
    { id: 1, itemId: 4, start: '2026-12-18', end: null },
    { id: 2, itemId: 1, start: '2026-10-21', end: '2026-10-24' },
    { id: 3, itemId: 9, start: '2026-09-30', end: '2026-10-09' },
    { id: 4, itemId: 6, start: '2026-11-09', end: '2026-11-12' }
  ],
  imports: [
    { id: 3, when: '2026-12-20', entity: 'purchases', file: 'compras_q4.csv', status: 'failed', imported: 0, rejected: 0, code: 'job_failed' },
    { id: 1, when: '2026-12-19', entity: 'items', file: 'articulos_diciembre.csv', status: 'succeeded', imported: 14, rejected: 0 },
    { id: 2, when: '2026-12-17', entity: 'sales', file: 'ventas_noviembre.xlsx', status: 'completed_with_rejections', imported: 4180, rejected: 12 }
  ]
};
window.DATA.itemById = function (id) { return window.DATA.items.filter(function (i) { return i.id === id; })[0]; };
window.DATA.supplierById = function (id) { return window.DATA.suppliers.filter(function (s) { return s.id === id; })[0]; };
