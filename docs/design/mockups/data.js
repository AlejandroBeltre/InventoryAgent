/* Fake data for the mockups. Invented businesses and products; no real people. Product and supplier names are user data, so they are not translated.
   Units follow the controlled list (S2-21): kinds weight, volume, count, packaging. Every quantity is an exact decimal with up to 3 places (Q19); items 16 and 17 are counted by weight. */
window.DATA = {
  units: [
    { code: 'g', kind: 'weight' }, { code: 'kg', kind: 'weight' }, { code: 'oz', kind: 'weight' }, { code: 'lb', kind: 'weight' },
    { code: 'mL', kind: 'volume' }, { code: 'L', kind: 'volume' }, { code: 'gal', kind: 'volume' },
    { code: 'unidad', kind: 'count' }, { code: 'docena', kind: 'count' },
    { code: 'bolsa', kind: 'packaging' }, { code: 'saco', kind: 'packaging' }, { code: 'caja', kind: 'packaging' }, { code: 'botella', kind: 'packaging' },
    { code: 'lata', kind: 'packaging' }, { code: 'paquete', kind: 'packaging' }, { code: 'barra', kind: 'packaging' }, { code: 'frasco', kind: 'packaging' }, { code: 'pallet', kind: 'packaging' }
  ],
  suppliers: [
    { id: 1, name: 'Distribuidora Caribe SRL' }, { id: 2, name: 'Molinos del Cibao' },
    { id: 3, name: 'L\u00E1cteos del Yaque' }, { id: 4, name: 'Importadora Santo Domingo' }
  ],
  items: [
    { id: 1, sku: 'ARR-001', name: 'Arroz selecto 5 lb', stockUnit: 'bolsa', netQty: 5, netUnit: 'lb', active: true, tier: 2 },
    { id: 2, sku: 'ARR-002', name: 'Arroz selecto 25 lb', stockUnit: 'saco', netQty: 25, netUnit: 'lb', active: true, tier: 1 },
    { id: 3, sku: 'ACE-010', name: 'Aceite de soya 1 L', stockUnit: 'botella', netQty: 1, netUnit: 'L', active: true, tier: 2, stale: true, lastData: '2026-10-02', demotedFrom: 3 },
    { id: 4, sku: 'LEC-020', name: 'Leche entera 1 L', stockUnit: 'unidad', netQty: 1, netUnit: 'L', active: true, tier: 1 },
    { id: 5, sku: 'HAB-031', name: 'Habichuelas rojas 1 lb', stockUnit: 'bolsa', netQty: 1, netUnit: 'lb', active: true, tier: 0 },
    { id: 6, sku: 'AZU-040', name: 'Az\u00FAcar crema 5 lb', stockUnit: 'bolsa', netQty: 5, netUnit: 'lb', active: true, tier: 2 },
    { id: 7, sku: 'CAF-050', name: 'Caf\u00E9 molido 454 g', stockUnit: 'paquete', netQty: 454, netUnit: 'g', active: true, tier: 3 },
    { id: 8, sku: 'SAL-060', name: 'Sal yodada 1 kg', stockUnit: 'bolsa', netQty: 1, netUnit: 'kg', active: true, tier: 1 },
    { id: 9, sku: 'HAR-070', name: 'Harina de trigo 2 lb', stockUnit: 'bolsa', netQty: 2, netUnit: 'lb', active: true, tier: 1, stale: true, lastData: '2026-09-28', demotedFrom: 2 },
    { id: 10, sku: 'ATU-090', name: 'At\u00FAn en aceite 140 g', stockUnit: 'lata', netQty: 140, netUnit: 'g', active: true, tier: 0 },
    { id: 11, sku: 'PAS-100', name: 'Espagueti 400 g', stockUnit: 'paquete', netQty: 400, netUnit: 'g', active: true, tier: 2 },
    { id: 12, sku: 'JAB-110', name: 'Jab\u00F3n de cuaba 200 g', stockUnit: 'barra', netQty: 200, netUnit: 'g', active: false, tier: 1 },
    { id: 13, sku: 'TOM-120', name: 'Salsa de tomate 8 oz', stockUnit: 'lata', netQty: 8, netUnit: 'oz', active: true, tier: 1 },
    { id: 14, sku: 'AGU-130', name: 'Agua 5 galones', stockUnit: 'botella', netQty: 5, netUnit: 'gal', active: true, tier: 3 },
    { id: 15, sku: 'FUN-140', name: 'Fundas pl\u00E1sticas', stockUnit: 'docena', netQty: null, netUnit: null, active: true, tier: 0 },
    { id: 16, sku: 'QUE-150', name: 'Queso blanco de freír', stockUnit: 'kg', netQty: null, netUnit: null, active: true, tier: 1 },
    { id: 17, sku: 'POL-160', name: 'Pollo fresco entero', stockUnit: 'lb', netQty: null, netUnit: null, active: true, tier: 1 }
  ],
  parts: [
    { id: 1, itemId: 1, supplierId: 2, moq: 20, pack: 10, packUnit: 'caja', lead: 7, cost: 245.5, active: true },
    { id: 2, itemId: 1, supplierId: 1, moq: 50, pack: 10, packUnit: 'caja', lead: 4, cost: 252, active: true },
    { id: 3, itemId: 4, supplierId: 3, moq: 24, pack: 12, packUnit: 'caja', lead: 3, cost: 68.25, active: true },
    { id: 4, itemId: 6, supplierId: 1, moq: 30, pack: 10, packUnit: 'caja', lead: 5, cost: 198, active: true },
    { id: 5, itemId: 14, supplierId: 4, moq: 4, pack: 4, packUnit: 'caja', lead: 4, cost: 118, active: true },
    { id: 6, itemId: 2, supplierId: 2, moq: 40, pack: 40, packUnit: 'pallet', lead: 6, cost: 980, active: false },
    { id: 7, itemId: 16, supplierId: 3, moq: 12.5, pack: 2.5, packUnit: 'caja', lead: 3, cost: 285, active: true }
  ],
  purchases: [
    { id: 13, itemId: 16, supplierId: 3, ordered: '2026-12-16', received: null, qty: 37.5, cost: 285 },
    { id: 14, itemId: 17, supplierId: 4, ordered: '2026-12-10', received: '2026-12-11', qty: 180.725, cost: 78.5 },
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
    { id: 11, itemId: 16, date: '2026-12-18', onHand: 12.375, source: 'count', stockout: false },
    { id: 12, itemId: 17, date: '2026-12-18', onHand: 64.5, source: 'count', stockout: false },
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
    { id: 7, itemId: 16, date: '2026-12-17', delta: -0.75, reason: 'damage', note: 'Recorte de bordes' },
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
/* Members of the organisation (S2-26, team.html). mfa: on, off, pending (setup started). link: when an unused one-time link expires. */
window.DATA.members = [
  { id: 1, email: 'maria.perez@costanorte.example', role: 'admin', mfa: 'on', required: true, me: true, active: true },
  { id: 2, email: 'jose.rosario@costanorte.example', role: 'approver', mfa: 'on', required: true, active: true },
  { id: 3, email: 'ana.mercedes@costanorte.example', role: 'approver', mfa: 'off', required: true, active: true },
  { id: 4, email: 'luis.santana@costanorte.example', role: 'approver', mfa: 'off', required: true, active: true, link: '2026-12-27T18:30:00Z' },
  { id: 5, email: 'carla.nunez@costanorte.example', role: 'buyer', mfa: 'off', required: false, active: true },
  { id: 6, email: 'pedro.guzman@costanorte.example', role: 'buyer', mfa: 'pending', required: false, active: true },
  { id: 7, email: 'rosa.diaz@costanorte.example', role: 'viewer', mfa: 'off', required: false, active: false }
];
