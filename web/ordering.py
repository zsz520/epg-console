"""One grouping/order definition shared by admin, public views and exports."""
from django.db.models import Case, When, Value, IntegerField,CharField,F,Q
from django.db.models.functions import StrIndex,Substr

GROUPS = ('央视', '卫视', '数字付费', '香港', '澳门', '台湾', '海外')
GROUP_PRIORITY = Case(*[When(Q(sort=name)|Q(sort__startswith=name+'|'), then=Value(index)) for index,name in enumerate(GROUPS)],
                      default=Value(len(GROUPS)), output_field=IntegerField())
PRIMARY_GROUP=Case(When(sort__contains='|',then=Substr('sort',1,StrIndex('sort',Value('|'))-1)),
                   default=F('sort'),output_field=CharField())
CHANNEL_ORDERING = (GROUP_PRIORITY, PRIMARY_GROUP, 'sort_order', 'id')


def ordered_channels(queryset):
    return queryset.order_by(*CHANNEL_ORDERING)
