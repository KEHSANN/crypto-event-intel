import math
from .base import BaseProvider, ProviderError
from .key_pool import KeyPool
GEMINI_BASE = 'https://generativelanguage.googleapis.com/v1beta'

class GeminiProvider(BaseProvider):
    name = 'gemini'
    def __init__(self,pool,embed_pool=None,**kwargs):
        super().__init__(pool,**kwargs)
        self.embed_pool = embed_pool if embed_pool is not None else KeyPool('gemini-embed',pool.keys)

    async def _chat_once(self,key,model_id,system,user,temperature,max_tokens,json_mode):
        gemma = 'gemma' in model_id.lower()
        gen = {'temperature':temperature,'maxOutputTokens':max_tokens}
        if json_mode and not gemma:
            gen['responseMimeType'] = 'application/json'
        body = {'contents':[{'role':'user','parts':[{'text':system+'\n\n'+user if gemma else user}]}],
                'generationConfig':gen}
        if not gemma:
            body['system_instruction'] = {'parts':[{'text':system}]}
        resp = await self.client.post(f'{GEMINI_BASE}/models/{model_id}:generateContent',
                                      headers={'x-goog-api-key':key},json=body)
        self._raise_for_status(resp,self.name)
        candidates = resp.json().get('candidates') or []
        if not candidates or candidates[0].get('finishReason') not in {None,'STOP'}:
            raise ProviderError('Gemini missing, blocked or truncated completion')
        parts = candidates[0].get('content',{}).get('parts',[])
        text = ''.join(p.get('text','') for p in parts if isinstance(p,dict) and not p.get('thought'))
        if not text.strip():
            raise ProviderError('Gemini empty completion')
        return text

    @staticmethod
    def normalize_vector(values, dimensions):
        if not isinstance(values,list) or len(values) != dimensions:
            raise ProviderError('Embedding dimension mismatch')
        if any(type(x) not in (int,float) or not math.isfinite(x) for x in values):
            raise ProviderError('Non-finite embedding')
        norm = math.sqrt(sum(x*x for x in values))
        if norm <= 0 or not math.isfinite(norm):
            raise ProviderError('Invalid embedding norm')
        return [x/norm for x in values]

    async def embed_many(self,texts,model_id,dimensions=1536):
        if not texts:
            return []
        if len(texts) > 100:
            raise ValueError('Embedding batch >100')
        async def call(key):
            requests = [{'model':'models/'+model_id,'content':{'parts':[{'text':
                'Represent the event, entities, actions and facts for news deduplication.\n'+text}]},
                'embedContentConfig':{'outputDimensionality':dimensions}} for text in texts]
            resp = await self.client.post(f'{GEMINI_BASE}/models/{model_id}:batchEmbedContents',
                                          headers={'x-goog-api-key':key},json={'requests':requests})
            self._raise_for_status(resp,'gemini-embed')
            rows = resp.json().get('embeddings')
            if not isinstance(rows,list) or len(rows) != len(texts):
                raise ProviderError('Embedding batch result count mismatch')
            return [self.normalize_vector(row.get('values'),dimensions) for row in rows]
        vectors, _ = await self._with_failover(call,what='embed',pool=self.embed_pool)
        return vectors

    async def embed(self,text,model_id,dimensions=1536):
        return (await self.embed_many([text],model_id,dimensions))[0]
