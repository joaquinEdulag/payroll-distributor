"""Offline administration: stop the service before clearing a safety fence."""
import argparse
import fcntl
import json
import re

from .config import Settings
from .jobs import Store


def main():
    parser = argparse.ArgumentParser(description='Administracion de periodos pendientes de verificacion')
    sub = parser.add_subparsers(dest='command',required=True)
    sub.add_parser('list-uncertain')
    release = sub.add_parser('release')
    release.add_argument('period',help='empresa:empleado:anio:semana (sin cero inicial en semana)')
    release.add_argument('--verified-absent',action='store_true',required=True,help='Confirmar revision manual en SharePoint y ausencia de carga pendiente')
    args = parser.parse_args()
    store = Store(Settings.from_env())
    if args.command == 'list-uncertain':
        print(json.dumps(store.list_uncertain(),indent=2)); return
    if not re.fullmatch(r'[0-9]+:[0-9]+:[0-9]{4}:[0-9]{1,2}',args.period):
        parser.error('Periodo invalido')
    with (store.dir/'worker.lock').open('a') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error('Detener primero el servicio payroll')
        c,e,y,w=args.period.split(':')
        store.clear_period((c,e,int(y),int(w)))
        print('Bloqueo local liberado. No se modifico SharePoint.')


if __name__=='__main__': main()
