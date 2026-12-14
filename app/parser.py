import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Payroll:
    company: str
    employee: str
    year: int
    week: int
    format: str
    priority: int
    filename: str

    @property
    def identity(self):
        return self.company, self.employee, self.year, self.week

    @property
    def canonical(self):
        return f'RE_{self.company}_Semanal_{self.year}_{self.week:02}_{self.employee}_PAYROLL.pdf'


class ParseError(ValueError):
    pass


class Parser:
    def __init__(self, settings):
        self.s = settings
        self.patterns = []
        if not isinstance(settings.patterns, list):
            raise ValueError('patterns.json debe ser una lista')
        names = set()
        for item in settings.patterns:
            if not item.get('enabled', True):
                continue
            name = item['name']
            if not isinstance(name, str) or not name or name in names:
                raise ValueError('Nombre de patron duplicado/invalido')
            names.add(name)
            rx = re.compile(item['pattern'], re.IGNORECASE | re.ASCII)
            if not {'company','employee','year','week'} <= rx.groupindex.keys():
                raise ValueError('Patron sin grupos obligatorios')
            self.patterns.append((int(item.get('priority',100)), name, rx))
        if not self.patterns:
            raise ValueError('No hay patrones habilitados')
        self.patterns.sort(key=lambda x: (x[0], x[1]))

    def parse(self, filename):
        if len(filename) > 200:
            raise ParseError('nombre_demasiado_largo')
        candidates = []
        for priority, name, rx in self.patterns:
            m = rx.fullmatch(filename)
            if not m:
                continue
            g = m.groupdict()
            if any(not v or not re.fullmatch(r'[0-9]+', v) for v in (g['company'],g['employee'],g['year'],g['week'])):
                raise ParseError('grupos_invalidos')
            candidates.append(Payroll(g['company'],g['employee'],int(g['year']),int(g['week']),name,priority,filename))
        if not candidates:
            raise ParseError('nomenclatura_desconocida')
        if len({p.identity for p in candidates}) != 1:
            raise ParseError('nomenclatura_ambigua')
        p = candidates[0]
        if not self.s.min_year <= p.year <= self.s.max_year or not self.s.min_week <= p.week <= self.s.max_week:
            raise ParseError('periodo_invalido')
        return p
