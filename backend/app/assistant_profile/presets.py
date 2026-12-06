"""Public, packaged avatar identifiers; no user-controlled filesystem paths."""
PRESETS = (
    {'id':'rail-fox','label':'山行小狐','url':'/assets/avatars/rail-fox.png'},
    {'id':'rail-robot','label':'列车机器人','url':'/assets/avatars/rail-robot.png'},
    {'id':'mountain-bird','label':'山间小鸟','url':'/assets/avatars/mountain-bird.png'},
)


def preset(identifier):
    for item in PRESETS:
        if item['id'] == identifier:
            return dict(item)
    raise ValueError('请选择有效的预设头像')
