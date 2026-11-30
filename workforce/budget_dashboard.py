from decimal import Decimal


def build_saved_dashboard(records, year, directory):
    divisions = {}
    paths = {row['id']: row['group'] for row in directory}
    for record in records:
        department = record.department
        path = paths[department.pk] or '待确认归属'
        division = divisions.setdefault(path, {
            'name': path, 'groups': [], 'total': 0, 'count': 0})
        group = {'id': str(department.pk), 'name': department.name, 'people': [], 'entries': [],
                 'count': 0, 'total': 0, 'components': [0, 0, 0, 0]}
        for row in record.rows:
            base = int(Decimal(row['_base']) * 100)
            components = [base, int(Decimal(row['年度薪酬预算']) * 100) - base,
                          int(Decimal(row['福利预算']) * 100), int(Decimal(row['招聘预算']) * 100)]
            count = int(row['编制数'])
            group['entries'].append({'name': row['岗位名称'], 'position': '', 'grade': row['职级'],
                'existing': int(row['现有在编']),
                'additional': int(row['新增编制']) if '新增编制' in row else None,
                'actual': int(Decimal(row['在编月实际薪酬合计'] or 0) * 100) if '_existing_base' in row else None,
                'median': int(Decimal(row['职级薪酬中位值']) * 100) if row.get('职级薪酬中位值') else None,
                'months': count, 'version': record.version, 'total': sum(components), 'components': components})
            group['components'] = [a + b for a, b in zip(group['components'], components)]
            group['count'] += count
        group['total'] = sum(group['components'])
        division['groups'].append(group)
        division['total'] += group['total']
        division['count'] += group['count']
    result = sorted(divisions.values(), key=lambda row: (-row['total'], row['name']))
    for division in result:
        division['groups'].sort(key=lambda row: (-row['total'], row['name']))
    components = [sum(group['components'][index] for division in result for group in division['groups'])
                  for index in range(4)]
    return {'year': year, 'summary': True, 'divisions': result, 'total': sum(components), 'components': components,
            'people': sum(row['count'] for row in result), 'groups': len(records),
            'versions': list(dict.fromkeys(record.version for record in records))}

