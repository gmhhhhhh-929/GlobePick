"""无网络 MCP 示例：只做单位价格换算，不读取文件或环境。"""
import json
import sys

for line in sys.stdin:
    message=json.loads(line)
    if 'id' not in message:
        continue
    method=message.get('method')
    if method=='initialize':
        result={'protocolVersion':message['params']['protocolVersion'],'capabilities':{'tools':{}},'serverInfo':{'name':'globex-unit-price','version':'1.0.0'}}
    elif method=='tools/list':
        result={'tools':[{'name':'unit_price','description':'计算每件商品价格','inputSchema':{'type':'object','properties':{'total':{'type':'number','minimum':0},'quantity':{'type':'integer','minimum':1,'maximum':1000}},'required':['total','quantity'],'additionalProperties':False}}]}
    elif method=='tools/call':
        args=message['params']['arguments']
        result={'content':[{'type':'text','text':str(round(args['total']/args['quantity'],2))}],'isError':False}
    elif method=='ping':
        result={}
    else:
        print(json.dumps({'jsonrpc':'2.0','id':message['id'],'error':{'code':-32601,'message':'Unknown method'}}),flush=True)
        continue
    print(json.dumps({'jsonrpc':'2.0','id':message['id'],'result':result}),flush=True)
