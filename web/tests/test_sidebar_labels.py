from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings


STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'
    },
}


@override_settings(STORAGES=STATIC)
class SidebarLabelTests(TestCase):
    def test_sidebar_uses_compact_labels(self):
        admin = get_user_model().objects.create_superuser(
            'sidebar-admin', password='test'
        )
        self.client.force_login(admin)

        response = self.client.get('/admin/')

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        sidebar = html.split('id="epg-navigation"', 1)[1].split('</aside>', 1)[0]
        for label in (
            '总览',
            '任务中心', '设置中心', '维护中心', '抓取日志', '环境变量',
            '台标管理', '别名管理', '频道体检', '修改记录', '目录变更',
            '异常通知', '来源健康', '访问日志', '接口密钥', '节目列表',
            '频道列表', '来源目录', 'XML 来源', '用户管理', '权限分组',
        ):
            self.assertIn(label, sidebar)
        for old_label in (
            '控制台总览',
            '修改记录与撤销', '来源目录变更', '来源健康状态',
            '网页访问日志', '接口访问密钥', '频道来源整理表', 'XMLTV 来源',
        ):
            self.assertNotIn(old_label, sidebar)
