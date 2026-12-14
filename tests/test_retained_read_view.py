"""Read-only ordinary owners must not unfold repeated immutable histories."""


from src.autoslice.finding_closure_ports import RetainedObject


def containers(value):
    pending=[value];seen=set()
    while pending:
        item=pending.pop()
        if isinstance(item,(dict,list)) and id(item) not in seen:
            seen.add(id(item));pending.extend(item.values() if isinstance(item,dict) else item)
    return len(seen)


def test_read_view_is_ordered_detached_and_public_mutable_occurrences_stay_independent():
    repeated={'z':[True,1,1.0,-0.0,0.0], 'a':{'汉':'字'}}
    doc=RetainedObject.from_value({'z':repeated,'a':repeated})
    first=doc.read_view();second=doc.read_view()
    assert first==second==doc.value()
    assert list(first)==['a','z'] and list(first['a'])==['a','z']
    assert first['a'] is first['z'] and first['a'] is not second['a']
    before=doc.sha256
    first['a']['a']['汉']='changed in detached snapshot'
    assert doc.sha256==before and second['a']['a']['汉']=='字'
    public=doc.value();public['a']['a']['汉']='caller mutation'
    assert public['z']['a']['汉']=='字' and doc.value()==second


def test_read_view_keeps_subclass_public_decoding_and_validation():
    class Alternate(RetainedObject):
        def value(self):return {'subclass':True}
    assert Alternate('{}').read_view()=={'subclass':True}
