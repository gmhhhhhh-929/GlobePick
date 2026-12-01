"""脚本可返回有界内联产物；只提供附件下载，不执行或内嵌 HTML/SVG。"""
import base64
import binascii
import json
import re
import csv
import io

TYPES={'.txt':'text/plain','.csv':'text/csv','.json':'application/json','.png':'image/png','.pdf':'application/pdf'}


def parse_artifacts(stdout):
    try:
        value=json.loads(stdout)
    except (ValueError,TypeError):
        return []
    if not isinstance(value,dict) or 'artifacts' not in value:
        return []
    artifacts=value['artifacts']
    if not isinstance(artifacts,list) or len(artifacts)>5:
        raise ValueError('最多返回 5 个产物')
    result=[];total=0;seen=set()
    for artifact in artifacts:
        if not isinstance(artifact,dict) or set(artifact)!={'name','data_base64'}:
            raise ValueError('产物需要 name 与 data_base64')
        name=artifact['name']
        if not isinstance(name,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}\.(txt|csv|json|png|pdf)',name) or name.casefold() in seen:
            raise ValueError('产物名称必须唯一且不包含路径；支持 txt/csv/json/png/pdf')
        seen.add(name.casefold())
        try:
            raw=base64.b64decode(artifact['data_base64'],validate=True)
        except (ValueError,TypeError,binascii.Error):
            raise ValueError('产物编码无效') from None
        total+=len(raw)
        if total>96*1024:
            raise ValueError('产物总大小不能超过 96 KiB')
        suffix='.'+name.rsplit('.',1)[1]
        if suffix in {'.txt','.csv','.json'}:
            try:
                text=raw.decode('utf-8')
                if suffix=='.json':
                    json.loads(text)
                if suffix=='.csv':
                    output=io.StringIO()
                    writer=csv.writer(output)
                    for row in csv.reader(io.StringIO(text)):
                        # 表格应用可能执行单元格公式；作为纯文本附件输出。
                        writer.writerow(["'"+cell if cell.lstrip().startswith(('=','+','-','@')) else cell for cell in row])
                    raw=output.getvalue().encode()
            except (UnicodeError,ValueError,csv.Error):
                raise ValueError('文本产物需要有效的 UTF-8 及对应格式') from None
        if suffix=='.png' and not raw.startswith(b'\x89PNG\r\n\x1a\n') or suffix=='.pdf' and not raw.startswith(b'%PDF-'):
            raise ValueError('产物格式与文件扩展名不符')
        result.append({'name':name,'mime_type':TYPES[suffix],'size':len(raw),'data_base64':base64.b64encode(raw).decode()})
    if sum(a['size'] for a in result)>96*1024:
        raise ValueError('产物总大小不能超过 96 KiB')
    return result
