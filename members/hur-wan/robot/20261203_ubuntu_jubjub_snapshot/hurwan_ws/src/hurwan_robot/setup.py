from setuptools import find_packages, setup

package_name = 'hurwan_robot'

setup(
    name=package_name,
    version='0.0.0',
    packages=find_packages(exclude=['test']),
    data_files=[
        ('share/ament_index/resource_index/packages',
            ['resource/' + package_name]),
        ('share/' + package_name, ['package.xml']),
    ],
    install_requires=['setuptools'],
    zip_safe=True,
    maintainer='ubuntu',
    maintainer_email='JetAuto@example.com',
    description='TODO: Package description',
    license='TODO: License declaration',
    extras_require={
        'test': [
            'pytest',
        ],
    },
    entry_points={
        'console_scripts': [
       	    'yolo_watch = hurwan_robot.yolo_watch:main',
            'trash_detector = hurwan_robot.trash_detector:main',
            'trash_tracker = hurwan_robot.trash_tracker:main',
        ],
    },
)
