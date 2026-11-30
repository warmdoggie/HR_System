"""备份及恢复演练；不修改正在使用的业务库。需要主机有Python与Docker Compose。"""
import argparse
import json
import subprocess
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def docker(*args, data=None):
    return subprocess.run(['docker', 'compose', 'exec', '-T', 'db', *args], input=data,
                          cwd=ROOT, check=True, capture_output=True).stdout


def signature(database):
    query = "SELECT count(*),coalesce(sum(amount),0)::text FROM workforce_costline; SELECT count(*) FROM workforce_assignment;"
    return docker('psql', '-U', 'hr_system', '-d', database, '-At', '-c', query).decode().strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--verify', action='store_true', help='将新备份恢复到独立临时库，核对明细条数、金额与人员快照条数')
    args = parser.parse_args()
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    folder = ROOT / 'backups'
    folder.mkdir(exist_ok=True)
    path = folder / f'hr-system-{stamp}.dump'
    before = signature('hr_system')
    path.write_bytes(docker('pg_dump', '-U', 'hr_system', '-d', 'hr_system', '-Fc'))
    print(f'备份已保存：{path}')
    result = {'file': path.name, 'source_signature_before': before, 'verified': False}
    if args.verify:
        # 固定前缀与纯数字时间戳，只删除本次创建的临时库。
        database = 'hr_restore_check_' + datetime.now().strftime('%Y%m%d%H%M%S%f')
        docker('createdb', '-U', 'hr_system', database)
        try:
            docker('pg_restore', '-U', 'hr_system', '-d', database, '--no-owner', '--no-acl', '--exit-on-error', data=path.read_bytes())
            restored = signature(database)
            after = signature('hr_system')
            if before != after:
                raise RuntimeError('备份期间有业务写入，请在停止写入后重新执行恢复演练。')
            if restored != before:
                raise RuntimeError('恢复结果与业务库签名不一致。')
            result.update(verified=True, restored_signature=restored)
            print('恢复演练通过：明细数量、金额与人员快照一致；当前业务库未被恢复操作改写。')
        finally:
            docker('dropdb', '-U', 'hr_system', database)
    path.with_suffix('.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
