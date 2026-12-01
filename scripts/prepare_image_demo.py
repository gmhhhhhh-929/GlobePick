"""把已有示意素材导出为独立演示清单；每份素材只绑定一个代表商品，不生成虚假实拍。"""
import argparse
import json
from pathlib import Path
from PIL import Image


def main():
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,default=Path('.research/multimodal/demo-catalog'));args=p.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    manifest=json.loads(Path('app/presentation/assets/product-media-v1.json').read_text())
    records=[]
    for key,asset in manifest['assets'].items():
        pid=next((pid for pid,ref in manifest['products'].items() if ref==key),None)
        if not pid: continue
        with Image.open(Path('frontend/public')/asset['url'].lstrip('/')) as src:
            image=src.convert('RGB')
            if 'cell' in asset:
                col,row=asset['cell']%4,asset['cell']//4
                image=image.crop((col*image.width//4,row*image.height//4,(col+1)*image.width//4,(row+1)*image.height//4))
            image.save(args.output/(key+'.png'))
        records.append({'id':'demo-'+key,'product_id':pid,'kind':'illustration','source':'globex-illustrations-v1','license':'project-owned-generated-illustration','approved':True,'file':key+'.png'})
    (args.output/'manifest.json').write_text(json.dumps(records,ensure_ascii=False,indent=2))
    print(json.dumps({'illustrations':len(records),'is_product_photo':False}))

if __name__=='__main__': main()
