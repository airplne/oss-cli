from setuptools import find_packages, setup


setup(
    name="oss-cli",
    version="0.2.0",
    description="Standalone bounded local OSS CLI with repo-scoped artifacts and approval-aware execution",
    package_dir={"": "src"},
    packages=find_packages(where="src"),
    package_data={"oss_cli": ["scripts/*.sh"]},
    include_package_data=True,
    python_requires=">=3.10",
    install_requires=[],
    entry_points={
        "console_scripts": [
            "oss=oss_cli.cli:main",
            "oss-chat=oss_cli.chat:main",
            "oss-agent=oss_cli.agent:main",
            "oss-verify=oss_cli.verify:main",
        ]
    },
)
