def ordered(rows, idx, numeric, desc):
 def missing(row): return row[idx] is None or str(row[idx]).strip() in ('','—')
 def key(row):
  v=row[idx]
  if numeric:
   try:return (0,int(v))
   except (ValueError,TypeError):return (1,str(v).casefold())
  return str(v).casefold()
 return sorted([r for r in rows if not missing(r)],key=key,reverse=desc)+[r for r in rows if missing(r)]
def setup(tree,callback):
 labels={c:tree.heading(c,'text') for c in tree['columns']}
 for c in labels: tree.heading(c,command=lambda k=c:callback(k))
 return labels
def headings(tree,labels,key,desc):
 for c,label in labels.items(): tree.heading(c,text=label+(' ▼' if desc else ' ▲') if c==key else label)
